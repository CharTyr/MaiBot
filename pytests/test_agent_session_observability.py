"""外接 ACP Agent 多会话隔离、并发调度、任务/Plan 可观测性与单点控停测试。"""

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import asyncio
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src.agent import messaging
from src.agent.acp_agent import AcpAgent, select_next_runnable_batch
from src.agent.config import AgentConfig
from src.agent.provider import AgentToolProvider
from src.agent.service import AgentService
from src.agent.tracker import DIRECT_SCOPE_KEY, SHARED_SCOPE_KEY
from src.core.tooling import ToolExecutionContext, ToolInvocation
from src.webui.routers import agent as agent_router


class _FakeMCPServer:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.port = 41234

    async def start(self) -> Dict[str, Any]:
        return {"type": "http", "name": "maibot-agent", "url": "http://127.0.0.1:41234/mcp", "headers": []}

    async def close(self) -> None:
        return None


class _FakeACPConnection:
    """可控的假 ACP 连接，支持多会话并发 prompt、原生 plan 通知、超时与取消验证。"""

    def __init__(
        self,
        update: Callable[[Dict[str, Any]], Awaitable[None]],
        *,
        capabilities: Optional[Dict[str, Any]] = None,
        prompt_handler: Optional[
            Callable[["_FakeACPConnection", str, List[Dict[str, Any]], asyncio.Event], Awaitable[Dict[str, Any]]]
        ] = None,
    ) -> None:
        self.update = update
        self.failure: Optional[Exception] = None
        self.capabilities = capabilities or {
            "mcpCapabilities": {"http": True},
            "promptCapabilities": {"image": True},
            "sessionCapabilities": {"resume": {}, "close": {}},
        }
        self._prompt_handler = prompt_handler
        self._seq = 0
        self.opened: List[Tuple[str, Optional[str]]] = []
        self.closed_sessions: List[str] = []
        self.cancelled_sessions: List[str] = []
        self._cancel_events: Dict[str, asyncio.Event] = {}
        self.prompts: List[Tuple[str, List[Dict[str, Any]]]] = []
        self.closed = False

    async def initialize(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        return self.capabilities

    async def open_session(
        self,
        cwd: str,
        mount: Optional[Dict[str, Any]],
        session_id: Optional[str],
        timeout: float,
    ) -> Dict[str, Any]:
        if session_id:
            self.opened.append(("resume", session_id))
            return {"sessionId": session_id}
        self._seq += 1
        sid = f"ext-sess-{self._seq}"
        self.opened.append(("new", sid))
        return {"sessionId": sid}

    async def select_model(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def notify(self, method: str, params: Dict[str, Any]) -> None:
        if method == "session/cancel":
            sid = str(params["sessionId"])
            self.cancelled_sessions.append(sid)
            event = self._cancel_events.get(sid)
            if event is not None:
                event.set()

    async def request(self, method: str, params: Dict[str, Any], timeout: Optional[float] = None) -> Any:
        if method == "session/close":
            self.closed_sessions.append(str(params["sessionId"]))
            return {}
        if method == "session/prompt":
            sid = str(params["sessionId"])
            prompt = list(params["prompt"])
            self.prompts.append((sid, prompt))
            cancel_event = asyncio.Event()
            self._cancel_events[sid] = cancel_event
            try:
                if self._prompt_handler is not None:
                    return await self._prompt_handler(self, sid, prompt, cancel_event)
                await self.update(
                    {
                        "sessionId": sid,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "messageId": f"msg-{len(self.prompts)}",
                            "content": {"type": "text", "text": f"done:{sid}"},
                        },
                    }
                )
                return {"stopReason": "end_turn"}
            finally:
                self._cancel_events.pop(sid, None)
        raise AssertionError(f"Unexpected method: {method}")

    async def close(self, timeout: float) -> None:
        self.closed = True


def _make_service(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    config: AgentConfig,
    *,
    chat_names: Optional[Dict[str, str]] = None,
) -> AgentService:
    service = AgentService(tmp_path)
    monkeypatch.setattr(AgentService, "config", property(lambda self: config))
    monkeypatch.setattr(service, "policy", lambda: "AGENT_POLICY_V1")

    async def fake_context() -> str:
        return "WORKSPACE_CTX"

    monkeypatch.setattr(service, "context", fake_context)
    names = chat_names or {}
    monkeypatch.setattr(service, "resolve_chat_name", lambda cid: names.get(cid, ""))
    return service


def _install_fake_transport(
    monkeypatch: pytest.MonkeyPatch,
    *,
    capabilities: Optional[Dict[str, Any]] = None,
    prompt_handler: Optional[
        Callable[[_FakeACPConnection, str, List[Dict[str, Any]], asyncio.Event], Awaitable[Dict[str, Any]]]
    ] = None,
) -> List[_FakeACPConnection]:
    created: List[_FakeACPConnection] = []

    def factory(update: Callable[[Dict[str, Any]], Awaitable[None]]) -> _FakeACPConnection:
        conn = _FakeACPConnection(update, capabilities=capabilities, prompt_handler=prompt_handler)
        created.append(conn)
        return conn

    monkeypatch.setattr("src.agent.acp_agent.ACPConnection", factory)
    monkeypatch.setattr("src.agent.acp_agent.ToolMCPServer", _FakeMCPServer)
    return created


def test_select_next_runnable_batch_isolates_origins_and_skips_busy_scopes() -> None:
    inbox = [
        {"id": "a1", "reply_to": "chat_a"},
        {"id": "a2", "reply_to": "chat_a"},
        {"id": "b1", "reply_to": "chat_b"},
        {"id": "b2", "reply_to": "chat_b"},
        {"id": "a3", "reply_to": "chat_a"},
    ]

    first = select_next_runnable_batch(inbox, busy_scopes=set(), scope_resolver=lambda r: r or DIRECT_SCOPE_KEY)
    assert first is not None
    assert first[0] == "chat_a"
    assert [item["id"] for item in first[1]] == ["a1", "a2"]

    second = select_next_runnable_batch(inbox, busy_scopes={"chat_a"}, scope_resolver=lambda r: r or DIRECT_SCOPE_KEY)
    assert second is not None
    assert second[0] == "chat_b"
    assert [item["id"] for item in second[1]] == ["b1", "b2"]

    none_left = select_next_runnable_batch(
        inbox,
        busy_scopes={"chat_a", "chat_b"},
        scope_resolver=lambda r: r or DIRECT_SCOPE_KEY,
    )
    assert none_left is None


@pytest.mark.asyncio
async def test_per_chat_isolation_and_lru_eviction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = AgentConfig(enabled=True, session_scope="per_chat", max_chat_sessions=2, max_concurrent_turns=1)
    service = _make_service(
        tmp_path, monkeypatch, cfg, chat_names={"chat_a": "群 A", "chat_b": "群 B", "chat_c": "群 C"}
    )
    conns = _install_fake_transport(monkeypatch)

    agent = AcpAgent(service)
    await agent.load()
    service.agent = agent

    await agent.enqueue("任务 A", reply_to="chat_a")
    await agent.enqueue("任务 B", reply_to="chat_b")
    await agent.run_turn()
    await agent.run_turn()

    assert len(conns) == 1
    conn = conns[0]
    assert conn.opened == [("new", "ext-sess-1"), ("new", "ext-sess-2")]
    assert conn.closed_sessions == []
    # 两个不同聊天的独立会话首次都应收到 policy。
    assert conn.prompts[0][1][0]["text"] == "AGENT_POLICY_V1"
    assert conn.prompts[1][1][0]["text"] == "AGENT_POLICY_V1"

    # 第三个聊天触发 LRU 淘汰最旧空闲会话（chat_a / ext-sess-1）。
    await agent.enqueue("任务 C", reply_to="chat_c")
    await agent.run_turn()
    assert conn.closed_sessions == ["ext-sess-1"]
    assert "chat_a" not in agent._open_sessions
    assert set(agent._open_sessions.keys()) == {"chat_b", "chat_c"}

    await agent.close()


@pytest.mark.asyncio
async def test_non_resumable_agent_does_not_persist_stale_session_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = AgentConfig(enabled=True, session_scope="per_chat")
    service = _make_service(tmp_path, monkeypatch, cfg)
    conns = _install_fake_transport(
        monkeypatch,
        capabilities={
            "mcpCapabilities": {"http": True},
            "promptCapabilities": {"image": False},
            "sessionCapabilities": {},
        },
    )

    agent = AcpAgent(service)
    await agent.load()
    service.agent = agent
    await agent.enqueue("第一轮", reply_to="chat_a")
    await agent.run_turn()
    assert conns[0].opened == [("new", "ext-sess-1")]
    await agent.close()

    # 模拟重启后重新加载，因外部 Agent 未声明 resume，不会带着旧 ID 调 session/resume。
    agent2 = AcpAgent(service)
    await agent2.load()
    service.agent = agent2
    await agent2.enqueue("第二轮", reply_to="chat_a")
    await agent2.run_turn()
    assert conns[1].opened == [("new", "ext-sess-1")]
    await agent2.close()


@pytest.mark.asyncio
async def test_concurrent_multi_chat_turns_eliminate_head_of_line_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = AgentConfig(enabled=True, session_scope="per_chat", max_concurrent_turns=2)
    service = _make_service(tmp_path, monkeypatch, cfg, chat_names={"chat_a": "长任务群", "chat_b": "私聊快任务"})

    both_started = asyncio.Event()
    release_a = asyncio.Event()
    active_sessions: List[str] = []
    finished_order: List[str] = []

    async def handler(
        conn: _FakeACPConnection, sid: str, prompt: List[Dict[str, Any]], cancel_event: asyncio.Event
    ) -> Dict[str, Any]:
        active_sessions.append(sid)
        if len(active_sessions) >= 2:
            both_started.set()
        if sid == "ext-sess-1":
            # 群 A 任务等待确认群 B 已真正并发进入，再等释放。
            await asyncio.wait_for(both_started.wait(), timeout=3.0)
            await asyncio.wait_for(release_a.wait(), timeout=3.0)
        finished_order.append(sid)
        return {"stopReason": "end_turn"}

    _install_fake_transport(monkeypatch, prompt_handler=handler)
    await service._reload()
    try:
        agent = service.require_agent()
        await agent.enqueue("慢任务 A1", reply_to="chat_a")
        await agent.enqueue("快任务 B1", reply_to="chat_b")

        # 两个聊天流应当并发执行，且 B1 在 A1 释放前即已完成并退出活跃槽位。
        await asyncio.wait_for(both_started.wait(), timeout=3.0)
        for _ in range(50):
            if service.status()["active_turns_count"] == 1:
                break
            await asyncio.sleep(0.02)
        assert finished_order == ["ext-sess-2"]
        assert service.status()["active_turns_count"] == 1

        release_a.set()
        for _ in range(50):
            if service.status()["active_turns_count"] == 0:
                break
            await asyncio.sleep(0.02)
        assert finished_order == ["ext-sess-2", "ext-sess-1"]
        assert service.status()["active_turns_count"] == 0
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_plan_updates_tool_tracking_and_privacy_scoped_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = AgentConfig(enabled=True, session_scope="per_chat", max_concurrent_turns=2)
    service = _make_service(tmp_path, monkeypatch, cfg, chat_names={"chat_a": "群 A", "chat_b": "私密群 B"})

    started_a = asyncio.Event()
    release_a = asyncio.Event()

    async def handler(
        conn: _FakeACPConnection, sid: str, prompt: List[Dict[str, Any]], cancel_event: asyncio.Event
    ) -> Dict[str, Any]:
        await conn.update(
            {
                "sessionId": sid,
                "update": {
                    "sessionUpdate": "plan",
                    "entries": [
                        {"content": "拉取网页", "status": "completed", "priority": "high"},
                        {"content": "核对数据", "status": "in_progress"},
                    ],
                },
            }
        )
        # 相同 plan 重复推送应去重，不在 rollout 中重复落盘。
        await conn.update(
            {
                "sessionId": sid,
                "update": {
                    "sessionUpdate": "plan",
                    "entries": [
                        {"content": "拉取网页", "status": "completed", "priority": "high"},
                        {"content": "核对数据", "status": "in_progress"},
                    ],
                },
            }
        )
        await conn.update(
            {
                "sessionId": sid,
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "tc-1",
                    "title": "web_fetch",
                    "status": "in_progress",
                    "rawInput": {"url": "https://example.com"},
                },
            }
        )
        if sid == "ext-sess-1":
            started_a.set()
            await asyncio.wait_for(release_a.wait(), timeout=3.0)
        await conn.update(
            {
                "sessionId": sid,
                "update": {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "tc-1",
                    "title": "web_fetch",
                    "status": "completed",
                    "rawOutput": {"ok": True},
                },
            }
        )
        return {"stopReason": "end_turn"}

    _install_fake_transport(monkeypatch, prompt_handler=handler)
    await service._reload()
    try:
        agent = service.require_agent()
        await agent.enqueue("A 敏感调研", reply_to="chat_a")
        await asyncio.wait_for(started_a.wait(), timeout=3.0)

        # WebUI / 全局视角可以看到群 A 的完整 plan 与工具状态。
        full_status = service.status()
        assert full_status["agent_state"] == "tool"
        assert len(full_status["active_tasks"]) == 1
        assert full_status["active_tasks"][0]["active_tool"] == "web_fetch"
        assert full_status["active_tasks"][0]["chat_name"] == "群 A"
        assert len(full_status["sessions"][0]["plan"]) == 2

        # 私密群 B 查询 agent_status 时绝不能泄露群 A 的任务与会话。
        provider = AgentToolProvider(service)
        b_res = await provider.invoke(
            ToolInvocation("agent_status", {}),
            ToolExecutionContext(session_id="chat_b", platform="qq", group_id="999", is_group_chat=True),
        )
        assert b_res.success
        b_payload = json.loads(b_res.content)
        assert b_payload["active_tasks"] == []
        assert b_payload["sessions"] == []

        # 群 A 查询 agent_status 可以看到自己的任务与计划。
        a_res = await provider.invoke(
            ToolInvocation("agent_status", {}),
            ToolExecutionContext(session_id="chat_a", platform="qq", group_id="111", is_group_chat=True),
        )
        assert a_res.success
        a_payload = json.loads(a_res.content)
        assert len(a_payload["active_tasks"]) == 1
        assert a_payload["sessions"][0]["plan"][1]["content"] == "核对数据"

        release_a.set()
        for _ in range(50):
            if service.status()["active_turns_count"] == 0:
                break
            await asyncio.sleep(0.02)

        plan_events = [
            ev for ev in agent.history.events() if any(item.get("display_kind") == "plan" for item in ev["items"])
        ]
        # 两次完全一致的 plan 通知应只落盘一条事件。
        assert len(plan_events) == 1
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_turn_timeout_cancels_single_turn_without_pausing_global_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = AgentConfig(enabled=True, session_scope="per_chat", acp_turn_timeout=0.15, acp_timeout=2.0)
    service = _make_service(tmp_path, monkeypatch, cfg, chat_names={"chat_a": "超时群", "chat_b": "正常群"})
    reported: List[Tuple[str, List[str], str]] = []

    async def fake_report_failure(svc: AgentService, target: str, task_ids: List[str], error: str) -> None:
        reported.append((target, list(task_ids), error))

    monkeypatch.setattr(messaging, "report_failure", fake_report_failure)

    async def handler(
        conn: _FakeACPConnection, sid: str, prompt: List[Dict[str, Any]], cancel_event: asyncio.Event
    ) -> Dict[str, Any]:
        if sid == "ext-sess-1":
            await asyncio.wait_for(cancel_event.wait(), timeout=2.0)
            return {"stopReason": "cancelled"}
        return {"stopReason": "end_turn"}

    conns = _install_fake_transport(monkeypatch, prompt_handler=handler)
    await service._reload()
    try:
        agent = service.require_agent()
        task_a = await agent.enqueue("卡死任务", reply_to="chat_a")
        for _ in range(50):
            if reported:
                break
            await asyncio.sleep(0.05)

        assert len(reported) == 1
        assert reported[0][0] == "chat_a"
        assert reported[0][1] == [task_a]
        assert "超时" in reported[0][2]
        assert not service.paused
        assert "ext-sess-1" in conns[0].cancelled_sessions

        # 全局队列未暂停，群 B 紧接着可以正常完成。
        task_b = await agent.enqueue("正常任务", reply_to="chat_b")
        for _ in range(50):
            recent = {t["task_id"]: t["status"] for t in service.status()["recent_tasks"]}
            if task_b in recent:
                break
            await asyncio.sleep(0.03)
        recent = {t["task_id"]: t["status"] for t in service.status()["recent_tasks"]}
        assert recent[task_a] == "timed_out"
        assert recent[task_b] == "completed"
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_cancel_queued_and_running_tasks_with_ownership_and_reset_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = AgentConfig(enabled=True, session_scope="per_chat", max_concurrent_turns=2, acp_timeout=2.0)
    service = _make_service(tmp_path, monkeypatch, cfg, chat_names={"chat_a": "群 A", "chat_b": "群 B"})

    started_a = asyncio.Event()
    started_b = asyncio.Event()
    release_b = asyncio.Event()

    async def handler(
        conn: _FakeACPConnection, sid: str, prompt: List[Dict[str, Any]], cancel_event: asyncio.Event
    ) -> Dict[str, Any]:
        if sid == "ext-sess-1":
            started_a.set()
            await asyncio.wait_for(cancel_event.wait(), timeout=2.0)
            return {"stopReason": "cancelled"}
        if sid == "ext-sess-2":
            started_b.set()
            await asyncio.wait_for(release_b.wait(), timeout=3.0)
            return {"stopReason": "end_turn"}
        return {"stopReason": "end_turn"}

    conns = _install_fake_transport(monkeypatch, prompt_handler=handler)
    await service._reload()
    try:
        agent = service.require_agent()
        task_a1 = await agent.enqueue("A1 运行中", reply_to="chat_a")
        task_b1 = await agent.enqueue("B1 并发运行中", reply_to="chat_b")
        await asyncio.wait_for(started_a.wait(), timeout=3.0)
        await asyncio.wait_for(started_b.wait(), timeout=3.0)

        # A2 在 A1 后排队；群 B 不能取消群 A 的排队或运行中任务。
        task_a2 = await agent.enqueue("A2 排队中", reply_to="chat_a")
        with pytest.raises(PermissionError):
            await service.cancel_task(task_id=task_a2, caller_chat_id="chat_b")
        with pytest.raises(PermissionError):
            await service.cancel_task(task_id=task_a1, caller_chat_id="chat_b")

        # 群 A 取消排队任务 A2。
        q_cancel = await service.cancel_task(task_id=task_a2, caller_chat_id="chat_a")
        assert q_cancel["cancelled"] is True
        assert q_cancel["stage"] == "queued"

        # 群 A 取消自己正在运行的回合 A1，不应打断并发中的群 B。
        r_cancel = await service.cancel_task(caller_chat_id="chat_a")
        assert r_cancel["cancelled"] is True
        assert r_cancel["stage"] == "running"
        assert "ext-sess-1" in conns[0].cancelled_sessions
        assert not service.paused
        assert "chat_b" in service._active_turns

        # 群 A 不能重置群 B 的会话，只能重置自己的会话。
        with pytest.raises(PermissionError):
            await service.reset_session("chat_b", caller_chat_id="chat_a")
        reset_res = await service.reset_session(caller_chat_id="chat_a")
        assert reset_res["reset"] is True
        assert reset_res["previous_session_id"] == "ext-sess-1"
        assert "ext-sess-1" in conns[0].closed_sessions

        # 释放群 B 让其正常结束。
        release_b.set()
        for _ in range(50):
            if service.status()["active_turns_count"] == 0:
                break
            await asyncio.sleep(0.02)
        recent = {t["task_id"]: t["status"] for t in service.status()["recent_tasks"]}
        assert recent[task_b1] == "completed"
        assert recent[task_a1] == "cancelled"
        assert recent[task_a2] == "cancelled"
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_unacknowledged_cancel_detaches_runaway_scope_without_killing_sibling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = AgentConfig(enabled=True, session_scope="per_chat", max_concurrent_turns=2, acp_timeout=0.1)
    service = _make_service(tmp_path, monkeypatch, cfg, chat_names={"chat_a": "失控群", "chat_b": "健康群"})

    started_a = asyncio.Event()
    started_b = asyncio.Event()
    release_b = asyncio.Event()

    async def handler(
        conn: _FakeACPConnection, sid: str, prompt: List[Dict[str, Any]], cancel_event: asyncio.Event
    ) -> Dict[str, Any]:
        if sid == "ext-sess-1":
            started_a.set()
            # 故意忽略 cancel_event，模拟外部 Agent 未确认取消。
            await asyncio.sleep(5.0)
            return {"stopReason": "end_turn"}
        started_b.set()
        await asyncio.wait_for(release_b.wait(), timeout=3.0)
        return {"stopReason": "end_turn"}

    conns = _install_fake_transport(monkeypatch, prompt_handler=handler)
    await service._reload()
    try:
        agent = service.require_agent()
        await agent.enqueue("A 忽略取消", reply_to="chat_a")
        task_b = await agent.enqueue("B 健康并发", reply_to="chat_b")
        await asyncio.wait_for(started_a.wait(), timeout=3.0)
        await asyncio.wait_for(started_b.wait(), timeout=3.0)

        await service.cancel_task(caller_chat_id="chat_a")
        # 失控会话映射已摘除，但共享连接未被关闭，健康兄弟会话 B 仍继续完成。
        assert not conns[0].closed
        assert "chat_a" not in agent._open_sessions
        assert "chat_b" in service._active_turns

        release_b.set()
        for _ in range(50):
            if service.status()["active_turns_count"] == 0:
                break
            await asyncio.sleep(0.02)
        recent = {t["task_id"]: t["status"] for t in service.status()["recent_tasks"]}
        assert recent[task_b] == "completed"
    finally:
        await service.stop()


def test_webui_agent_router_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = AgentConfig(enabled=True, session_scope="per_chat", max_concurrent_turns=2)
    service = _make_service(tmp_path, monkeypatch, cfg, chat_names={"chat_a": "技术交流群"})

    agent = AcpAgent(service)
    agent.history.load()
    agent.tracker.register_queued("t-1", "chat_a", "chat_a", "测试任务")
    agent.inbox.append(
        {
            "id": "t-1",
            "time": "2026-12-09T10:00:00+08:00",
            "kind": "user",
            "reply_to": "chat_a",
            "scope_key": "chat_a",
            "chat_id": "chat_a",
            "items": [],
        }
    )
    service.agent = agent
    monkeypatch.setattr(agent_router, "agent_service", service)

    async def passthrough_main_loop(coro: Any) -> Any:
        return await coro

    monkeypatch.setattr(agent_router, "run_on_main_loop", passthrough_main_loop)
    monkeypatch.setattr(agent_router.chat_manager, "sessions", {"chat_a": SimpleNamespace(session_id="chat_a")})

    app = FastAPI()
    app.include_router(agent_router.router, prefix="/api/webui")
    client = TestClient(app)

    res_status = client.get("/api/webui/agent")
    assert res_status.status_code == 200
    body = res_status.json()
    assert body["session_scope"] == "per_chat"
    assert body["max_concurrent_turns"] == 2
    assert body["queued_tasks"][0]["chat_name"] == "技术交流群"

    res_events = client.get("/api/webui/agent/events?after=0")
    assert res_events.status_code == 200
    ev_body = res_events.json()
    assert ev_body["queued"][0]["chat_name"] == "技术交流群"
    assert ev_body["sessions"][0]["chat_name"] == "技术交流群"

    res_cancel = client.post("/api/webui/agent/cancel", json={"task_id": "t-1"})
    assert res_cancel.status_code == 200
    assert res_cancel.json()["cancelled"] is True
    assert res_cancel.json()["stage"] == "queued"

    res_reset = client.post("/api/webui/agent/sessions/reset", json={"scope_key": "chat_a"})
    assert res_reset.status_code == 200
    assert res_reset.json()["reset"] is True
    assert SHARED_SCOPE_KEY == "__shared__"


@pytest.mark.asyncio
async def test_session_load_replays_silently_without_duplicating_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """仅声明 loadSession 的外部 Agent 通过 session/load 恢复，回放期内屏蔽历史消息重复入账。"""
    from src.agent.acp import resolve_resume_method

    assert resolve_resume_method({"sessionCapabilities": {"resume": {}}, "loadSession": True}) == "resume"
    assert resolve_resume_method({"loadSession": True}) == "load"
    assert resolve_resume_method({}) is None

    service = _make_service(tmp_path, monkeypatch, AgentConfig(enabled=True, session_scope="per_chat"))
    agent = AcpAgent(service)
    service.agent = agent
    agent.backend_state["sessions"] = {"chat_load": {"session_id": "sess-load-1"}}

    opened_methods: List[str] = []

    class _LoadOnlyConn:
        failure: Optional[Exception] = None

        async def open_session(
            self,
            cwd: str,
            mount: Dict[str, Any],
            session_id: Optional[str],
            timeout: float,
            *,
            resume_method: str = "resume",
        ) -> Dict[str, Any]:
            opened_methods.append(resume_method)
            # 模拟 session/load 期间对端回放历史消息与最新计划
            await agent._update(
                {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": "旧历史回放正文"},
                    },
                }
            )
            await agent._update(
                {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "plan_update",
                        "plan": {"type": "markdown", "content": "- [x] 已完成步骤\n- [ ] 待办步骤"},
                    },
                }
            )
            return {"modes": {"currentModeId": "default", "availableModes": []}}

        async def select_model(self, cfg: Any, session: Any, sid: str) -> None:
            return None

    agent.connection = _LoadOnlyConn()  # type: ignore[assignment]
    agent._mount = {"type": "http", "url": "http://127.0.0.1:1/mcp"}
    agent._remote_cwd = str(service.workspace)
    agent.capabilities = {"loadSession": True}

    sid = await agent.connect("chat_load")
    assert sid == "sess-load-1"
    assert opened_methods == ["load"]
    # 历史正文被回放闸门屏蔽，不写入 rollout
    assert agent.history.events(0) == []
    # 计划状态仍被静默恢复
    snap = agent.tracker.snapshot(
        inbox=agent.inbox,
        scope_resolver=agent.scope_key_for,
        chat_name_resolver=lambda cid: cid,
    )
    assert len(snap["sessions"][0]["plan"]) == 2
    assert snap["sessions"][0]["plan"][0]["status"] == "completed"


@pytest.mark.asyncio
async def test_idle_watchdog_resets_on_activity_and_ignores_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """活跃度看门狗仅在收到真实进展事件时重置，纯 usage_update 静音超过阈值会触发取消。"""
    service = _make_service(
        tmp_path,
        monkeypatch,
        AgentConfig(enabled=True, session_scope="per_chat", acp_turn_timeout=5.0, acp_idle_timeout=0.08),
    )
    agent = AcpAgent(service)
    service.agent = agent

    cancelled_sids: List[str] = []

    class _SilentMetaConn:
        failure: Optional[Exception] = None

        async def open_session(
            self, cwd: str, mount: Any, session_id: Optional[str], timeout: float, **kw: Any
        ) -> Dict[str, Any]:
            return {"sessionId": "sess-idle-1"}

        async def select_model(self, cfg: Any, session: Any, sid: str) -> None:
            return None

        async def notify(self, method: str, params: Dict[str, Any]) -> None:
            if method == "session/cancel":
                cancelled_sids.append(params["sessionId"])

        async def request(self, method: str, params: Dict[str, Any], timeout: Optional[float] = None) -> Dict[str, Any]:
            assert method == "session/prompt"
            sid = params["sessionId"]
            # 先发 1 次真实思考进展（重置一次），随后只发 usage_update（不应重置静音计时）
            await asyncio.sleep(0.04)
            await agent._update(
                {
                    "sessionId": sid,
                    "update": {
                        "sessionUpdate": "agent_thought_chunk",
                        "content": {"type": "text", "text": "正在检索…"},
                    },
                }
            )
            for _ in range(5):
                await asyncio.sleep(0.03)
                await agent._update(
                    {
                        "sessionId": sid,
                        "update": {"sessionUpdate": "usage_update", "usage": {"totalTokens": 1234}},
                    }
                )
            return {"stopReason": "end_turn"}

        async def close(self, timeout: float) -> None:
            return None

    agent.connection = _SilentMetaConn()  # type: ignore[assignment]
    agent._mount = {"type": "http", "url": "http://127.0.0.1:1/mcp"}
    agent._remote_cwd = str(service.workspace)
    agent.capabilities = {"sessionCapabilities": {"resume": {}}}

    task_id = await agent.enqueue("慢任务", reply_to="chat_idle")
    with pytest.raises(Exception, match="连续无真实进展"):
        await agent.run_batch("chat_idle", list(agent.inbox))
    assert cancelled_sids == ["sess-idle-1"]
    rec = agent.tracker.find_task(task_id)
    assert rec is not None and rec.status == "timed_out"


@pytest.mark.asyncio
async def test_acp_v1_plan_thought_usage_tool_truncation_and_stderr_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 plan_update/plan_removed、agent_thought、usage_update、超大工具输出截断与 stderr 脱敏。"""
    from src.agent.acp import sanitize_acp_stderr

    redacted = sanitize_acp_stderr(
        "Authorization: Bearer abc123.def_456 sk-secretkey99999 /home/alice/project",
        home_dir="/home/alice",
    )
    assert "abc123" not in redacted
    assert "sk-secretkey99999" not in redacted
    assert "Bearer [redacted]" in redacted
    assert "~/project" in redacted

    service = _make_service(tmp_path, monkeypatch, AgentConfig(enabled=True, session_scope="per_chat"))
    agent = AcpAgent(service)
    service.agent = agent
    agent._session_to_scope["ext-v1"] = "chat_v1"
    agent.tracker.mark_running("chat_v1", "chat_v1", ["t-v1"], "ext-v1")

    await agent._update(
        {
            "sessionId": "ext-v1",
            "update": {
                "sessionUpdate": "agent_thought",
                "content": [{"type": "text", "text": "第一步分析日志"}],
            },
        }
    )
    await agent._update(
        {
            "sessionId": "ext-v1",
            "update": {
                "sessionUpdate": "usage_update",
                "usage": {"inputTokens": 300, "outputTokens": 120, "totalTokens": 420},
            },
        }
    )
    await agent._update(
        {
            "sessionId": "ext-v1",
            "update": {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "tc-huge",
                "title": "read_file",
                "status": "completed",
                "rawOutput": {"text": "X" * 30000},
            },
        }
    )
    await agent._update(
        {
            "sessionId": "ext-v1",
            "update": {
                "sessionUpdate": "plan_update",
                "plan": {
                    "type": "items",
                    "entries": [
                        {"content": "收集日志", "status": "completed"},
                        {"content": "定位根因", "status": "in_progress"},
                    ],
                },
            },
        }
    )

    snap = agent.tracker.snapshot(
        inbox=[],
        scope_resolver=lambda x: x,
        chat_name_resolver=lambda cid: cid,
    )
    sess = snap["sessions"][0]
    assert sess["last_thought"] == "第一步分析日志"
    assert sess["usage"] == {"total_tokens": 420, "input_tokens": 300, "output_tokens": 120}
    assert len(sess["plan"]) == 2
    tool_entry = [e for e in agent.history.events(0) if e["items"][0].get("display_kind") == "tool_result"][-1]
    assert "[truncated " in tool_entry["items"][0]["output"]
    assert len(tool_entry["items"][0]["output"]) < 17000

    await agent._update({"sessionId": "ext-v1", "update": {"sessionUpdate": "plan_removed", "planId": "p1"}})
    snap2 = agent.tracker.snapshot(inbox=[], scope_resolver=lambda x: x, chat_name_resolver=lambda cid: cid)
    assert snap2["sessions"][0]["plan"] == []
