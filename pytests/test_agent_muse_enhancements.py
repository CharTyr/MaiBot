"""Muse ACP 专项优化测试：sandbox:// 附图、单连接混拉、resource_link 去重、hybrid [DEFER_MCP]、resume 容错与实时 thought。"""

from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image

import asyncio
import pytest

from src.agent import messaging
from src.agent.acp import ACPRequestError
from src.agent.acp_agent import AcpAgent
from src.agent.config import AgentConfig
from src.agent.service import AgentService
from sqlmodel import SQLModel, create_engine

from src.common.database.database_model import FileAsset, FileBinding, FileParse
from src.files.config import FilesConfig
from src.files.service import FileService
from src.files.store import FileStore


def _png_bytes(color: Tuple[int, int, int] = (24, 144, 255)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (8, 8), color=color).save(buf, format="PNG")
    return buf.getvalue()


class _FakeRuntime:
    def __init__(self) -> None:
        self.tasks: List[Dict[str, Any]] = []

    def enqueue_internal_task(self, **kwargs: Any) -> Dict[str, Any]:
        self.tasks.append(kwargs)
        return {"task_id": f"planner-task-{len(self.tasks)}"}


def _make_service(tmp_path: Path, *, reply_delivery: str = "hybrid") -> Tuple[AgentService, Path]:
    service = AgentService()
    service.root = tmp_path / "agent_data"
    service.root.mkdir(parents=True, exist_ok=True)
    ws = service.root / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    cfg = AgentConfig(
        enabled=True,
        reply_delivery=reply_delivery,
        session_scope="per_chat",
        max_concurrent_turns=2,
        connection="custom",
        acp_command="/bin/true",
        acp_cwd=str(ws),
        acp_timeout=5.0,
        acp_turn_timeout=30.0,
    )
    service._config_override = cfg  # type: ignore[attr-defined]
    return service, ws


@pytest.mark.asyncio
async def test_agent_talk_sandbox_images_and_files_single_batch_fetch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, ws = _make_service(tmp_path)
    monkeypatch.setattr(type(service), "config", property(lambda self: self._config_override))
    agent = AcpAgent(service)
    service.agent = agent

    engine = create_engine(f"sqlite:///{tmp_path / 'files.db'}")
    SQLModel.metadata.create_all(
        engine,
        tables=[FileAsset.__table__, FileBinding.__table__, FileParse.__table__],
    )
    fs = FileService(
        FileStore(tmp_path / "files_store", engine, FilesConfig(max_file_mib=10)), enabled_provider=lambda: True
    )
    monkeypatch.setattr("src.agent.files.get_file_service", lambda: fs)
    monkeypatch.setattr("src.files.service.get_file_service", lambda: fs)
    try:
        target = "chat-muse-img"
        runtime = _FakeRuntime()
        monkeypatch.setattr(messaging, "resolve_allowed_chat", lambda svc, cid: cid)
        monkeypatch.setattr(messaging.chat_manager, "get_session_name", lambda cid: "测试群")
        monkeypatch.setattr(
            "src.chat.heart_flow.heartflow_manager.heartflow_manager.get_or_create_heartflow_chat",
            lambda cid: asyncio.sleep(0, result=runtime),
        )
        monkeypatch.setattr("src.agent.files._resolve_sandbox_fetcher_python", lambda svc: Path("/usr/bin/python3"))

        batch_calls: List[List[str]] = []
        png = _png_bytes()

        async def fake_batch(svc: Any, refs: List[str], max_bytes: int) -> List[Dict[str, Any]]:
            batch_calls.append(list(refs))
            out: List[Dict[str, Any]] = []
            for ref in refs:
                if ref.endswith("chart.png"):
                    out.append({"ok": True, "data": png, "filename": "chart.png", "mime_type": "image/png"})
                elif ref.endswith("bundle.zip"):
                    out.append(
                        {
                            "ok": True,
                            "data": b"PK\x03\x04zipdata",
                            "filename": "bundle.zip",
                            "mime_type": "application/zip",
                        }
                    )
                else:
                    out.append({"ok": False, "error": "not found in sandbox"})
            return out

        monkeypatch.setattr("src.agent.files._fetch_sandbox_files_batch", fake_batch)

        agent._active_scopes.add(target)
        agent._relayed_targets[target] = set()
        agent._relayed_file_names[target] = set()

        receipt = await messaging.tell(
            service,
            service.agent_id,
            "图和压缩包都做好了",
            target=target,
            images=["sandbox://workspace/chart.png", "sandbox://workspace/missing.png"],
            files=["sandbox://workspace/bundle.zip"],
        )
        assert receipt["delivered"] is True
        assert receipt["async_images"] is True
        assert receipt["queued_images"] == 2
        assert receipt["queued_files"] == 1
        assert "chart.png" in agent._relayed_file_names[target]
        assert "bundle.zip" in agent._relayed_file_names[target]

        await asyncio.gather(*list(messaging._BACKGROUND_RELAY_TASKS))

        # Both images and files fetched in ONE single Noise batch call!
        assert len(batch_calls) == 1
        assert set(batch_calls[0]) == {
            "sandbox://workspace/chart.png",
            "sandbox://workspace/missing.png",
            "sandbox://workspace/bundle.zip",
        }
        assert len(runtime.tasks) == 1
        delivered = runtime.tasks[0]
        assert len(delivered["images"]) == 1
        assert delivered["images"][0].binary_data == png
        assert "bundle.zip" in delivered["text"]
        assert "missing.png" in delivered["text"]
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_acp_agent_dedups_relayed_resource_links_and_handles_defer_mcp_and_thoughts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, ws = _make_service(tmp_path, reply_delivery="hybrid")
    monkeypatch.setattr(type(service), "config", property(lambda self: self._config_override))
    agent = AcpAgent(service)
    service.agent = agent

    # 1. Verify tracker receives live agent_thought_chunk preview
    agent._session_to_scope["ext-1"] = "chat-1"
    agent.tracker.mark_running("chat-1", "chat-1", ["t1"], "ext-1")
    await agent._update(
        {
            "sessionId": "ext-1",
            "update": {
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": "正在用浏览器读取贴吧原帖…"},
            },
        }
    )
    snap = agent.tracker.snapshot(inbox=[], scope_resolver=lambda cid: cid, chat_name_resolver=lambda cid: cid)
    assert snap["sessions"][0]["last_thought"] == "正在用浏览器读取贴吧原帖…"

    # 2. Verify resource_link dedup when agent_talk already relayed the same basename
    class _FakeConn:
        def __init__(self, reply_text: str, *, emit_resource: bool = False, fail_resume_once: bool = False) -> None:
            self.reply_text = reply_text
            self.emit_resource = emit_resource
            self.fail_resume_once = fail_resume_once
            self.open_calls: List[Optional[str]] = []
            self.failure: Optional[Exception] = None

        async def open_session(
            self,
            cwd: str,
            mount: Any,
            session_id: Optional[str],
            timeout: float,
            *,
            resume_method: str = "resume",
        ) -> Dict[str, Any]:
            self.open_calls.append(session_id)
            if session_id and self.fail_resume_once:
                self.fail_resume_once = False
                raise ACPRequestError({"code": -32602, "message": "unknown session"})
            return {"sessionId": session_id or "ext-fresh-1"}

        async def select_model(self, cfg: Any, session: Any, sid: str) -> None:
            return None

        async def close(self, timeout: float = 1.0) -> None:
            return None

        async def request(self, method: str, params: Dict[str, Any], timeout: Optional[float] = None) -> Dict[str, Any]:
            assert method == "session/prompt"
            sid = params["sessionId"]
            if self.emit_resource:
                artifact = ws / "bundle.zip"
                artifact.write_bytes(b"PK\x03\x04zip")
                agent.note_agent_relay("chat-dedup", file_refs=["sandbox://workspace/bundle.zip"])
                await agent._update(
                    {
                        "sessionId": sid,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {
                                "type": "resource_link",
                                "uri": artifact.resolve().as_uri(),
                                "name": "bundle.zip",
                                "mimeType": "application/zip",
                                "size": 7,
                            },
                        },
                    }
                )
            await agent._update(
                {
                    "sessionId": sid,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": self.reply_text},
                    },
                }
            )
            return {"stopReason": "end_turn"}

    delivered_host: List[str] = []

    async def fake_deliver_host(svc: Any, target: str, task_id: str, text: str, files: Any = None) -> None:
        delivered_host.append(text)

    monkeypatch.setattr("src.agent.messaging.deliver_host_reply", fake_deliver_host)
    monkeypatch.setattr("src.agent.files.ingest_acp_resource_file", lambda *a, **kw: pytest.fail("should be deduped"))

    # Case A: session/resume failure falls back to session/new + [DEFER_MCP] skips host delivery
    conn_defer = _FakeConn("[DEFER_MCP]\n正在后台抓取贴吧，稍后通过 MCP 回传。", fail_resume_once=True)
    agent.connection = conn_defer  # type: ignore[assignment]
    agent.capabilities = {"mcpCapabilities": {"http": True}, "sessionCapabilities": {"resume": {}}}
    agent._mount = {"type": "http", "name": "maibot", "url": "http://127.0.0.1/mcp"}
    agent._remote_cwd = str(ws)
    agent.backend_state["sessions"] = {"chat-defer": {"session_id": "stale-sess-1"}}

    task_id = await agent.enqueue("帮我查一下", reply_to="chat-defer")
    await agent.run_batch("chat-defer", list(agent.inbox))
    assert conn_defer.open_calls == ["stale-sess-1", None]
    assert agent._open_sessions["chat-defer"] == "ext-fresh-1"
    assert delivered_host == []
    assert agent.tracker.find_task(task_id).status == "completed"  # type: ignore[union-attr]

    # Case B: resource_link with same basename as agent_talk(files=...) is deduped and not re-ingested
    conn_dedup = _FakeConn("已通过 MCP 发送给群聊", emit_resource=True)
    agent.connection = conn_dedup  # type: ignore[assignment]
    await agent.enqueue("打包发我", reply_to="chat-dedup")
    await agent.run_batch("chat-dedup", list(agent.inbox))
    assert delivered_host == []


def test_policy_includes_hybrid_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, _ = _make_service(tmp_path, reply_delivery="hybrid")
    monkeypatch.setattr(type(service), "config", property(lambda self: self._config_override))
    monkeypatch.setattr("src.agent.service.load_prompt", lambda name, **kw: "BASE_POLICY")
    policy_text = service.policy()
    assert "BASE_POLICY" in policy_text
    assert "[DEFER_MCP]" in policy_text
    assert "sandbox://workspace/..." in policy_text
