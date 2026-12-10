"""外接 ACP Agent 权限审批策略、动态模式/配置协商、stdio↔HTTP MCP 桥接与认证错误诊断测试。"""

from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import asyncio
import json
import os
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src.agent.acp import ACPConnection, ACPRequestError, build_mcp_server_mount
from src.agent.acp_agent import AcpAgent
from src.agent.config import AgentConfig
from src.agent.mcp_server import ToolMCPServer
from src.agent.policy import (
    auto_allow_decision,
    evaluate_permission_policy,
    extract_changed_paths,
    is_within_workspace,
    pick_permission_option,
)
from src.agent.service import AgentService
from src.core.tooling import (
    ToolAvailabilityContext,
    ToolExecutionContext,
    ToolInvocation,
    ToolProvider,
    ToolExecutionResult,
    ToolSpec,
)
from src.webui.routers import agent as agent_router


class _FakeMCPServer:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.port = 41235

    async def start(self) -> Dict[str, Any]:
        return {
            "type": "http",
            "name": "maibot-agent",
            "url": "http://127.0.0.1:41235/mcp",
            "headers": [{"name": "Authorization", "value": "Bearer test-secret-token"}],
        }

    async def close(self) -> None:
        return None


class _GovernanceFakeACPConnection:
    """支持权限回调、modes/configOptions 与挂载记录的假 ACP 连接。"""

    def __init__(
        self,
        update: Callable[[Dict[str, Any]], Awaitable[None]],
        *,
        capabilities: Optional[Dict[str, Any]] = None,
        session_payload: Optional[Dict[str, Any]] = None,
        prompt_handler: Optional[
            Callable[
                ["_GovernanceFakeACPConnection", str, List[Dict[str, Any]], asyncio.Event],
                Awaitable[Dict[str, Any]],
            ]
        ] = None,
    ) -> None:
        self.update = update
        self.permission_handler: Optional[Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]] = None
        self.failure: Optional[Exception] = None
        self.capabilities = capabilities or {
            "mcpCapabilities": {"http": True},
            "promptCapabilities": {"image": True},
            "sessionCapabilities": {"resume": {}, "close": {}},
        }
        self._session_payload = session_payload or {}
        self._prompt_handler = prompt_handler
        self._seq = 0
        self.mounts: List[Dict[str, Any]] = []
        self.mode_requests: List[Tuple[str, str]] = []
        self.config_requests: List[Dict[str, Any]] = []
        self.permission_outcomes: List[Dict[str, Any]] = []
        self._cancel_events: Dict[str, asyncio.Event] = {}

    async def initialize(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        return self.capabilities

    async def open_session(
        self,
        cwd: str,
        mount: Dict[str, Any],
        session_id: Optional[str],
        timeout: float,
        *,
        resume_method: str = "resume",
    ) -> Dict[str, Any]:
        _ = (cwd, timeout, resume_method)
        self.mounts.append(dict(mount))
        if session_id:
            return {"sessionId": session_id, **self._session_payload}
        self._seq += 1
        return {"sessionId": f"gov-sess-{self._seq}", **self._session_payload}

    async def select_model(self, *args: Any, **kwargs: Any) -> Optional[Dict[str, Any]]:
        return None

    async def notify(self, method: str, params: Dict[str, Any]) -> None:
        if method == "session/cancel":
            ev = self._cancel_events.get(str(params["sessionId"]))
            if ev is not None:
                ev.set()

    async def request(self, method: str, params: Dict[str, Any], timeout: Optional[float] = None) -> Any:
        _ = timeout
        if method == "session/close":
            return {}
        if method == "session/set_mode":
            self.mode_requests.append((str(params["sessionId"]), str(params["modeId"])))
            return {}
        if method == "session/set_config_option":
            self.config_requests.append(dict(params))
            return {
                "configOptions": [
                    {
                        "id": params["configId"],
                        "name": "思考深度",
                        "category": "thought_level",
                        "type": "select",
                        "currentValue": str(params["value"]),
                        "options": [
                            {"value": "low", "name": "低"},
                            {"value": "high", "name": "高"},
                        ],
                    }
                ]
            }
        if method == "session/prompt":
            sid = str(params["sessionId"])
            prompt = list(params["prompt"])
            cancel_event = asyncio.Event()
            self._cancel_events[sid] = cancel_event
            try:
                if self._prompt_handler is not None:
                    return await self._prompt_handler(self, sid, prompt, cancel_event)
                return {"stopReason": "end_turn"}
            finally:
                self._cancel_events.pop(sid, None)
        raise AssertionError(f"Unexpected method: {method}")

    async def ask_permission(self, params: Dict[str, Any]) -> Dict[str, Any]:
        assert self.permission_handler is not None
        outcome = await self.permission_handler(params)
        self.permission_outcomes.append(outcome)
        return outcome

    async def close(self, timeout: float) -> None:
        _ = timeout


def _make_service(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    config: AgentConfig,
    *,
    chat_names: Optional[Dict[str, str]] = None,
) -> AgentService:
    service = AgentService(tmp_path)
    monkeypatch.setattr(AgentService, "config", property(lambda self: config))
    monkeypatch.setattr(service, "policy", lambda: "POLICY_V1")

    async def fake_context() -> str:
        return "CTX"

    monkeypatch.setattr(service, "context", fake_context)
    names = chat_names or {}
    monkeypatch.setattr(service, "resolve_chat_name", lambda cid: names.get(cid, ""))
    return service


def test_policy_workspace_containment_handles_symlinks_and_unknown_paths(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    escape_link = workspace / "link_out"
    escape_link.symlink_to(outside)

    # 工作区内新文件合法
    assert is_within_workspace(["subdir/new_file.txt"], str(workspace)) is True
    # 符号链接逃逸被 realpath containment 拦截
    assert is_within_workspace(["link_out/secret.txt"], str(workspace)) is False
    # 不可解析路径 / 未知操作 fail-closed
    assert extract_changed_paths({"rawInput": {"path": "~/secret.txt"}}) == "unknown"
    assert (
        extract_changed_paths({"content": [{"type": "diff", "changes": [{"operation": "chmod", "path": "a.py"}]}]})
        == "unknown"
    )
    assert is_within_workspace("unknown", str(workspace)) is False

    # read_only 仅放行只读，拒绝写入和执行
    disp_read, _ = evaluate_permission_policy("read_only", {"kind": "read"}, cwd=str(workspace))
    disp_edit, within_ws = evaluate_permission_policy(
        "read_only",
        {"kind": "edit", "locations": [{"path": "ok.py"}]},
        cwd=str(workspace),
    )
    assert disp_read == "allow"
    assert disp_edit == "deny"
    assert within_ws is True

    # ask 模式下会话宽授权不能绕过工作区边界逃逸
    grants = {"edit:write_file"}
    disp_in, ws_in = evaluate_permission_policy(
        "ask",
        {"kind": "edit", "name": "write_file", "locations": [{"path": "ok.py"}]},
        cwd=str(workspace),
        session_grants=grants,
    )
    disp_out, ws_out = evaluate_permission_policy(
        "ask",
        {"kind": "edit", "name": "write_file", "locations": [{"path": "link_out/evil.py"}]},
        cwd=str(workspace),
        session_grants=grants,
    )
    assert (disp_in, ws_in) == ("allow", True)
    assert (disp_out, ws_out) == ("ask", False)

    # 选项匹配与取消回退
    options = [
        {"optionId": "opt-allow", "kind": "allow_once", "name": "Allow"},
        {"optionId": "opt-always", "kind": "allow_always", "name": "Always"},
        {"optionId": "opt-reject", "kind": "reject_once", "name": "Reject"},
    ]
    assert pick_permission_option(options, "allow_always") == {
        "outcome": {"outcome": "selected", "optionId": "opt-always"}
    }
    assert pick_permission_option(options, "reject_always") == {
        "outcome": {"outcome": "selected", "optionId": "opt-reject"}
    }
    assert pick_permission_option([], "allow_once") == {"outcome": {"outcome": "cancelled"}}

    # 默认策略必须为 always_allow，且优先选中 allow_always；allow_once 策略则优先选中 allow_once
    assert AgentConfig().acp_permission_policy == "always_allow"
    assert auto_allow_decision("always_allow") == "allow_always"
    assert auto_allow_decision("allow_once") == "allow_once"
    assert evaluate_permission_policy("always_allow", {"kind": "execute"})[0] == "allow"
    assert pick_permission_option(options, auto_allow_decision("always_allow")) == {
        "outcome": {"outcome": "selected", "optionId": "opt-always"}
    }
    assert pick_permission_option(options, auto_allow_decision("allow_once")) == {
        "outcome": {"outcome": "selected", "optionId": "opt-allow"}
    }


@pytest.mark.asyncio
async def test_interactive_permission_enrichment_allow_always_and_idle_watchdog_pause(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    config = AgentConfig(
        enabled=True,
        session_scope="per_chat",
        acp_cwd=str(workspace),
        acp_permission_policy="ask",
        acp_idle_timeout=0.15,
        acp_turn_timeout=10.0,
    )
    service = _make_service(tmp_path, monkeypatch, config, chat_names={"chat_a": "研发群", "chat_b": "私聊B"})

    perm_requested = asyncio.Event()
    options = [
        {"optionId": "allow-1", "kind": "allow_once", "name": "Allow once"},
        {"optionId": "allow-all", "kind": "allow_always", "name": "Allow always"},
        {"optionId": "deny-1", "kind": "reject_once", "name": "Reject"},
    ]

    async def prompt_handler(
        conn: _GovernanceFakeACPConnection,
        sid: str,
        prompt: List[Dict[str, Any]],
        cancel_event: asyncio.Event,
    ) -> Dict[str, Any]:
        _ = (prompt, cancel_event)
        # 1. 先发送带完整信息的 tool_call 通知，随后发送仅含 toolCallId 的权限请求
        await conn.update(
            {
                "sessionId": sid,
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "tc-edit-1",
                    "kind": "edit",
                    "title": "修改 notes.md",
                    "name": "write_file",
                    "locations": [{"path": "notes.md"}],
                    "rawInput": {"path": "notes.md"},
                    "status": "pending",
                },
            }
        )
        perm_task = asyncio.create_task(
            conn.ask_permission(
                {
                    "sessionId": sid,
                    "toolCall": {"toolCallId": "tc-edit-1"},
                    "options": options,
                }
            )
        )
        await asyncio.sleep(0.02)
        perm_requested.set()
        first_outcome = await perm_task
        assert first_outcome == {"outcome": {"outcome": "selected", "optionId": "allow-all"}}

        # 2. 同一会话再次发起同类工作区内写入，应命中 allow_always 会话缓存自动放行
        second_outcome = await conn.ask_permission(
            {
                "sessionId": sid,
                "toolCall": {
                    "toolCallId": "tc-edit-2",
                    "kind": "edit",
                    "name": "write_file",
                    "locations": [{"path": "notes2.md"}],
                },
                "options": options,
            }
        )
        assert second_outcome == {"outcome": {"outcome": "selected", "optionId": "allow-1"}}
        return {"stopReason": "end_turn"}

    created: List[_GovernanceFakeACPConnection] = []

    def factory(update: Callable[[Dict[str, Any]], Awaitable[None]]) -> _GovernanceFakeACPConnection:
        conn = _GovernanceFakeACPConnection(update, prompt_handler=prompt_handler)
        created.append(conn)
        return conn

    monkeypatch.setattr("src.agent.acp_agent.ACPConnection", factory)
    monkeypatch.setattr("src.agent.acp_agent.ToolMCPServer", _FakeMCPServer)

    agent = AcpAgent(service)
    await agent.load()
    service.agent = agent
    await agent.enqueue("帮我更新笔记", reply_to="chat_a")
    batch = list(agent.inbox)

    run_task = asyncio.create_task(agent.run_batch("chat_a", batch))
    await asyncio.wait_for(perm_requested.wait(), 2.0)

    # 审批卡片应补全 tool_kind / changed_paths / within_workspace，并对其他聊天隔离
    full_status = service.status()
    assert len(full_status["pending_permissions"]) == 1
    perm_card = full_status["pending_permissions"][0]
    assert perm_card["tool_kind"] == "edit"
    assert perm_card["changed_paths"] == ["notes.md"]
    assert perm_card["within_workspace"] is True
    assert perm_card["chat_name"] == "研发群"
    assert service.status(chat_id="chat_b")["pending_permissions"] == []

    # 等待超过 acp_idle_timeout（0.15s），审批等待期不应误触发静音超时
    await asyncio.sleep(0.25)
    assert not run_task.done()

    # 批准 allow_always，任务顺利完成
    resolved = await service.respond_permission(perm_card["request_id"], "allow_always")
    assert resolved["resolved"] is True
    await asyncio.wait_for(run_task, 2.0)
    assert service.status()["pending_permissions"] == []
    await agent.close()


@pytest.mark.asyncio
async def test_cancel_unblocks_pending_permission_waiter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = AgentConfig(enabled=True, session_scope="per_chat", acp_permission_policy="ask")
    service = _make_service(tmp_path, monkeypatch, config)
    perm_started = asyncio.Event()
    cancelled_outcome: List[Dict[str, Any]] = []

    async def prompt_handler(
        conn: _GovernanceFakeACPConnection,
        sid: str,
        prompt: List[Dict[str, Any]],
        cancel_event: asyncio.Event,
    ) -> Dict[str, Any]:
        _ = prompt
        perm_task = asyncio.create_task(
            conn.ask_permission(
                {
                    "sessionId": sid,
                    "toolCall": {"toolCallId": "tc-exec", "kind": "execute", "title": "run rm"},
                    "options": [{"optionId": "allow-1", "kind": "allow_once", "name": "Allow"}],
                }
            )
        )
        await asyncio.sleep(0.02)
        perm_started.set()
        outcome = await perm_task
        cancelled_outcome.append(outcome)
        await cancel_event.wait()
        return {"stopReason": "cancelled"}

    monkeypatch.setattr(
        "src.agent.acp_agent.ACPConnection",
        lambda update: _GovernanceFakeACPConnection(update, prompt_handler=prompt_handler),
    )
    monkeypatch.setattr("src.agent.acp_agent.ToolMCPServer", _FakeMCPServer)

    agent = AcpAgent(service)
    await agent.load()
    service.agent = agent
    await agent.enqueue("执行命令", reply_to="chat_a")
    run_task = asyncio.create_task(agent.run_batch("chat_a", list(agent.inbox)))

    await asyncio.wait_for(perm_started.wait(), 2.0)
    assert len(service.status()["pending_permissions"]) == 1

    run_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run_task

    assert cancelled_outcome == [{"outcome": {"outcome": "cancelled"}}]
    assert service.status()["pending_permissions"] == []
    await agent.close()


@pytest.mark.asyncio
async def test_dynamic_modes_config_options_dedup_and_webui_routes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = AgentConfig(enabled=True, session_scope="per_chat")
    service = _make_service(tmp_path, monkeypatch, config, chat_names={"chat_a": "测试群"})

    initial_session_payload = {
        "modes": {
            "currentModeId": "code",
            "availableModes": [
                {"id": "code", "name": "编码"},
                {"id": "plan", "name": "规划"},
            ],
        },
        "configOptions": [
            {
                "id": "thought_level",
                "name": "思考深度",
                "category": "thought_level",
                "type": "select",
                "currentValue": "low",
                "options": [
                    {
                        "groupId": "default",
                        "name": "默认分组",
                        "options": [
                            {"value": "low", "name": "低"},
                            {"value": "high", "name": "高"},
                        ],
                    }
                ],
            },
            {
                "id": "fast_mode",
                "name": "快速模式",
                "type": "boolean",
                "currentValue": False,
            },
        ],
    }

    created: List[_GovernanceFakeACPConnection] = []

    def factory(update: Callable[[Dict[str, Any]], Awaitable[None]]) -> _GovernanceFakeACPConnection:
        conn = _GovernanceFakeACPConnection(update, session_payload=initial_session_payload)
        created.append(conn)
        return conn

    monkeypatch.setattr("src.agent.acp_agent.ACPConnection", factory)
    monkeypatch.setattr("src.agent.acp_agent.ToolMCPServer", _FakeMCPServer)

    agent = AcpAgent(service)
    await agent.load()
    service.agent = agent
    sid = await agent.connect("chat_a")

    snap = service.status()
    session_info = next(item for item in snap["sessions"] if item["scope_key"] == "chat_a")
    assert session_info["modes"]["current_mode_id"] == "code"
    assert [opt["id"] for opt in session_info["config_options"]] == ["thought_level", "fast_mode"]
    assert [c["value"] for c in session_info["config_options"][0]["options"]] == ["low", "high"]

    # 动态切换模式和配置项
    mode_resp = await service.set_session_mode("chat_a", "plan")
    assert mode_resp["mode_id"] == "plan"
    assert created[0].mode_requests == [(sid, "plan")]

    cfg_resp = await service.set_session_config("chat_a", "thought_level", "high")
    assert cfg_resp["value"] == "high"
    assert created[0].config_requests[-1] == {
        "sessionId": sid,
        "configId": "thought_level",
        "value": "high",
    }

    # 收到带 category=mode 的 config_option_update 后，modes 应自动去重隐藏，避免重复渲染
    await agent._update(
        {
            "sessionId": sid,
            "update": {
                "sessionUpdate": "config_option_update",
                "configOptions": [
                    {
                        "id": "mode",
                        "name": "模式",
                        "category": "mode",
                        "type": "select",
                        "currentValue": "plan",
                        "options": [
                            {"value": "code", "name": "编码"},
                            {"value": "plan", "name": "规划"},
                        ],
                    }
                ],
            },
        }
    )
    snap_after = service.status()
    session_after = next(item for item in snap_after["sessions"] if item["scope_key"] == "chat_a")
    assert session_after["modes"] is None
    assert session_after["config_options"][0]["category"] == "mode"

    # WebUI Router 路由验证
    monkeypatch.setattr(agent_router, "agent_service", service)

    async def _direct_run(coro: Any) -> Any:
        return await coro

    monkeypatch.setattr(agent_router, "run_on_main_loop", _direct_run)

    app = FastAPI()
    app.include_router(agent_router.router, prefix="/api/webui")
    client = TestClient(app)

    events_res = client.get("/api/webui/agent/events?after=0")
    assert events_res.status_code == 200
    assert events_res.json()["pending_permissions"] == []

    bad_perm = client.post(
        "/api/webui/agent/permissions/respond",
        json={"request_id": "missing", "decision": "allow_once"},
    )
    assert bad_perm.status_code == 400

    mode_api = client.post(
        "/api/webui/agent/sessions/mode",
        json={"scope_key": "chat_a", "mode_id": "code"},
    )
    assert mode_api.status_code == 200
    assert mode_api.json()["mode_id"] == "code"

    cfg_api = client.post(
        "/api/webui/agent/sessions/config",
        json={"scope_key": "chat_a", "config_id": "thought_level", "value": "low"},
    )
    assert cfg_api.status_code == 200
    assert cfg_api.json()["value"] == "low"
    await agent.close()


class _EchoToolProvider(ToolProvider):
    provider_name = "echo_test"
    provider_type = "test"

    async def list_tools(self, context: Optional[ToolAvailabilityContext] = None) -> List[ToolSpec]:
        _ = context
        return [
            ToolSpec(
                name="ping_bridge",
                description="Echo ping for MCP stdio bridge test",
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "text": {"type": "string"},
                        "delay": {"type": "number"},
                    },
                    "required": ["text"],
                },
            )
        ]

    async def invoke(
        self,
        invocation: ToolInvocation,
        context: Optional[ToolExecutionContext] = None,
    ) -> ToolExecutionResult:
        _ = context
        delay = float(invocation.arguments.get("delay") or 0)
        if delay > 0:
            await asyncio.sleep(delay)
        return ToolExecutionResult(
            tool_name=invocation.tool_name,
            success=True,
            content=f"pong:{invocation.arguments.get('text', '')}",
        )

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_mcp_transport_auto_adaptation_and_live_stdio_http_bridge(tmp_path: Path) -> None:
    http_mount = {
        "type": "http",
        "name": "maibot-agent",
        "url": "http://127.0.0.1:41235/mcp",
        "headers": [{"name": "Authorization", "value": "Bearer super-secret-tok"}],
    }

    # 1. 支持 HTTP MCP 时保持直连
    direct = build_mcp_server_mount({"mcpCapabilities": {"http": True}}, http_mount)
    assert direct["type"] == "http"

    # 2. 远程连接且不支持 HTTP MCP 时显式报错（不做静默失败）
    with pytest.raises(ValueError, match="远程工作目录"):
        build_mcp_server_mount({"mcpCapabilities": {"http": False}}, http_mount, remote_cwd="/remote/proj")

    # 3. 本机无 HTTP MCP 时自动构造 stdio 桥接，令牌只进环境变量不进 args
    stdio_mount = build_mcp_server_mount({"mcpCapabilities": {}}, http_mount)
    assert "command" in stdio_mount
    assert stdio_mount["args"] == ["-m", "src.agent.mcp_stdio_bridge"]
    assert "super-secret-tok" not in " ".join(stdio_mount["args"])
    env_map = {item["name"]: item["value"] for item in stdio_mount["env"]}
    assert env_map["MAIBOT_MCP_BRIDGE_URL"] == "http://127.0.0.1:41235/mcp"
    assert env_map["MAIBOT_MCP_BRIDGE_TOKEN"] == "super-secret-tok"

    # 4. 真实启动本机 ToolMCPServer + 独立 stdio 桥接子进程，完成完整 MCP 握手与 tools/call
    mcp_server = ToolMCPServer([_EchoToolProvider()], "__test_bridge__", timeout=10.0)
    real_http_mount = await mcp_server.start()
    try:
        real_stdio_mount = build_mcp_server_mount(
            {"mcpCapabilities": {"http": False}},
            real_http_mount,
            python_executable=sys.executable,
        )
        proc_env = {
            **os.environ,
            # 注入无效代理环境变量，验证 stdio↔HTTP 桥接强制直连本机回环不被代理劫持
            "HTTP_PROXY": "http://127.0.0.1:1",
            "HTTPS_PROXY": "http://127.0.0.1:1",
            "ALL_PROXY": "http://127.0.0.1:1",
            **{item["name"]: item["value"] for item in real_stdio_mount["env"]},
        }
        proc = await asyncio.create_subprocess_exec(
            real_stdio_mount["command"],
            *real_stdio_mount["args"],
            cwd=str(tmp_path),
            env=proc_env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert proc.stdin is not None and proc.stdout is not None
        try:

            async def rpc(payload: Dict[str, Any], expect_reply: bool = True) -> Optional[Dict[str, Any]]:
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
                await proc.stdin.drain()
                if not expect_reply:
                    return None
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=10.0)
                return json.loads(line.decode("utf-8"))

            init_reply = await rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "test-bridge-client", "version": "1.0"},
                    },
                }
            )
            assert init_reply is not None and "result" in init_reply
            await rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect_reply=False)

            list_reply = await rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            assert list_reply is not None
            tool_names = [tool["name"] for tool in list_reply["result"]["tools"]]
            assert "ping_bridge" in tool_names

            call_reply = await rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "ping_bridge", "arguments": {"text": "hello-acp"}},
                }
            )
            assert call_reply is not None
            assert call_reply["result"]["content"][0]["text"] == "pong:hello-acp"

            # 并发发出先慢后快两条 tools/call，验证桥接线程池并发转发无队头阻塞（快请求应先返回）
            slow_req = {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "ping_bridge", "arguments": {"text": "slow", "delay": 0.25}},
            }
            fast_req = {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "ping_bridge", "arguments": {"text": "fast", "delay": 0.0}},
            }
            proc.stdin.write((json.dumps(slow_req) + "\n" + json.dumps(fast_req) + "\n").encode("utf-8"))
            await proc.stdin.drain()
            first_line = json.loads((await asyncio.wait_for(proc.stdout.readline(), timeout=10.0)).decode("utf-8"))
            second_line = json.loads((await asyncio.wait_for(proc.stdout.readline(), timeout=10.0)).decode("utf-8"))
            assert first_line["id"] == 11
            assert first_line["result"]["content"][0]["text"] == "pong:fast"
            assert second_line["id"] == 10
            assert second_line["result"]["content"][0]["text"] == "pong:slow"
        finally:
            if proc.stdin is not None:
                proc.stdin.close()
            await asyncio.wait_for(proc.wait(), timeout=5.0)
    finally:
        await mcp_server.close()


def test_acp_auth_required_error_formatting() -> None:
    err = ACPRequestError(
        {
            "code": -32000,
            "message": "Authentication required",
            "data": {"hint": "run `claude login`"},
        },
        auth_methods=[
            {
                "id": "env",
                "name": "API 密钥",
                "type": "env_var",
                "vars": [{"name": "ANTHROPIC_API_KEY"}],
            }
        ],
    )
    assert err.is_auth_required is True
    assert "ACP -32000" in str(err)
    assert "run `claude login`" in str(err)
    assert "ANTHROPIC_API_KEY" in str(err)

    normal = ACPRequestError({"code": -32602, "message": "Invalid params"})
    assert normal.is_auth_required is False
    assert str(normal).startswith("ACP: ")


@pytest.mark.asyncio
async def test_acp_connection_dispatches_permission_without_blocking_read_loop() -> None:
    """确认 session/request_permission 在等待审批期间不会阻塞 _read_loop 处理后续响应。"""
    updates: List[Dict[str, Any]] = []
    release_perm = asyncio.Event()
    perm_entered = asyncio.Event()
    sent_payloads: List[Dict[str, Any]] = []

    async def on_update(params: Dict[str, Any]) -> None:
        updates.append(params)

    async def on_perm(params: Dict[str, Any]) -> Dict[str, Any]:
        _ = params
        perm_entered.set()
        await release_perm.wait()
        return {"outcome": {"outcome": "selected", "optionId": "allow-1"}}

    conn = ACPConnection(on_update, permission_handler=on_perm)
    reader = asyncio.StreamReader()
    conn.stdout = reader

    async def fake_send(payload: Dict[str, Any]) -> None:
        sent_payloads.append(payload)

    conn.send = fake_send  # type: ignore[method-assign]
    conn._reader = asyncio.create_task(conn._read_loop())

    try:
        # 先推入一条挂起等待人工确认的权限请求
        reader.feed_data(
            (
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 99,
                        "method": "session/request_permission",
                        "params": {"sessionId": "s1", "options": [{"optionId": "allow-1", "kind": "allow_once"}]},
                    }
                )
                + "\n"
            ).encode("utf-8")
        )
        await asyncio.wait_for(perm_entered.wait(), 2.0)

        # 在权限尚未放行时，另一个并发会话的 session/update 必须立即被消费
        reader.feed_data(
            (
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {"sessionId": "s2", "update": {"sessionUpdate": "agent_message_chunk"}},
                    }
                )
                + "\n"
            ).encode("utf-8")
        )
        await asyncio.sleep(0.05)
        assert len(updates) == 1
        assert updates[0]["sessionId"] == "s2"

        # 放行权限后，写出 JSON-RPC 审批回执
        release_perm.set()
        await asyncio.sleep(0.05)
        assert any(
            msg.get("id") == 99 and msg.get("result") == {"outcome": {"outcome": "selected", "optionId": "allow-1"}}
            for msg in sent_payloads
        )
    finally:
        reader.feed_eof()
        await conn.close(1.0)
