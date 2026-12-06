"""离线测试：MaiBot <-> ACP Agent 双向通用文件传输、安全守卫与真实 museai-acp --mock 端到端闭环。"""

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import base64
import json
import sys

import pytest
from sqlmodel import SQLModel, create_engine

from src.agent import messaging
from src.agent.acp_agent import AcpAgent
from src.agent.config import AgentConfig
from src.agent.files import (
    ingest_acp_resource_file,
    resolve_inbound_files,
    resolve_outbound_files,
)
from src.agent.provider import AgentToolProvider
from src.core.tooling import ToolExecutionContext, ToolInvocation
from src.files.config import FilesConfig
from src.files.models import FileAsset, FileBinding, FileParse
from src.files.service import FileService
from src.files.store import FileStore


class _FakeRuntime:
    def __init__(self) -> None:
        self._focus_group = None
        self.tasks: List[Dict[str, Any]] = []

    def enqueue_internal_task(self, **kwargs: Any) -> Dict[str, Any]:
        task_id = f"planner-task-{len(self.tasks) + 1}"
        self.tasks.append({"task_id": task_id, **kwargs})
        return {"task_id": task_id}


def _make_file_service(tmp_path: Path, *, enabled: bool = True) -> FileService:
    engine = create_engine(f"sqlite:///{tmp_path / 'files.db'}")
    SQLModel.metadata.create_all(
        engine,
        tables=[FileAsset.__table__, FileBinding.__table__, FileParse.__table__],
    )
    store = FileStore(tmp_path / "files_store", engine, FilesConfig(max_file_mib=10))
    return FileService(store, enabled_provider=lambda: enabled)


def _patch_chat_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, session_id: str, file_service: FileService):
    runtime = _FakeRuntime()
    session = SimpleNamespace(
        session_id=session_id,
        platform="qq",
        group_id="902106123",
        user_id="",
        last_active_timestamp=1000.0,
    )
    sessions = {session_id: session}
    fake_cm = SimpleNamespace(
        sessions=sessions,
        get_session_by_session_id=lambda sid: sessions.get(sid),
        get_session_name=lambda sid: "测试群" if sid == session_id else sid,
    )
    monkeypatch.setattr(messaging, "chat_manager", fake_cm)
    cm_mod = sys.modules["src.chat.message_receive.chat_manager"]
    monkeypatch.setattr(cm_mod, "chat_manager", fake_cm)

    async def get_or_create(sid: str):
        assert sid == session_id
        return runtime

    import importlib
    hf_mod = importlib.import_module("src.chat.heart_flow.heartflow_manager")
    monkeypatch.setattr(
        hf_mod,
        "heartflow_manager",
        SimpleNamespace(get_or_create_heartflow_chat=get_or_create),
    )
    monkeypatch.setattr("src.agent.files.get_file_service", lambda: file_service)
    return runtime, session


@pytest.mark.asyncio
async def test_outbound_and_inbound_file_resolution_and_ssrf_guards(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    file_service = _make_file_service(tmp_path)
    session_id = "group-file-chat"
    _patch_chat_env(monkeypatch, tmp_path, session_id, file_service)

    workspace = tmp_path / "agent_ws"
    workspace.mkdir()
    service = SimpleNamespace(
        workspace=workspace,
        agent_id="agent:main",
        config=AgentConfig(enabled=True, allow_groups=["qq:902106123"]),
    )

    # 1. Outbound: QQ attachment already registered in FileService -> staged into agent workspace
    src_asset = await file_service.create(session_id, "2026年财报.pdf", b"%PDF-1.7-report", "application/pdf")
    staged = await resolve_outbound_files(service, session_id, [src_asset.file_ref])
    assert len(staged) == 1
    assert staged[0]["file_ref"] == src_asset.file_ref
    assert staged[0]["name"] == "2026年财报.pdf"
    assert staged[0]["mime_type"] == "application/pdf"
    assert Path(staged[0]["path"]).read_bytes() == b"%PDF-1.7-report"
    assert Path(staged[0]["path"]).resolve().is_relative_to(workspace.resolve())

    # 2. Inbound via MCP data URI -> registered as new FileAsset in target session
    b64 = base64.b64encode(b"col1,col2\n1,2\n").decode("ascii")
    data_uri = f"data:text/csv;name=分析结果.csv;base64,{b64}"
    inbound = await resolve_inbound_files(service, session_id, [data_uri])
    assert len(inbound) == 1
    assert inbound[0]["name"] == "分析结果.csv"
    assert inbound[0]["mime_type"] == "text/csv"
    saved_blob = file_service.store.path(inbound[0]["file_ref"])
    assert saved_blob.read_bytes() == b"col1,col2\n1,2\n"

    # 3. Inbound via workspace file path works; escaping workspace is rejected
    ws_file = workspace / "out.txt"
    ws_file.write_text("from workspace", encoding="utf-8")
    inbound_ws = await resolve_inbound_files(service, session_id, ["out.txt"])
    assert inbound_ws[0]["name"] == "out.txt"
    assert file_service.store.path(inbound_ws[0]["file_ref"]).read_bytes() == b"from workspace"

    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    with pytest.raises(ValueError, match="工作目录"):
        await resolve_inbound_files(service, session_id, [str(outside)])

    # 4. SSRF guard blocks loopback/private HTTP(S) URLs
    with pytest.raises(ValueError, match="仅支持公开|非公网"):
        await resolve_inbound_files(service, session_id, ["http://127.0.0.1:8001/secret"])
    with pytest.raises(ValueError, match="非公网"):
        await resolve_inbound_files(service, session_id, ["https://127.0.0.1/secret.pdf"])

    # 5. ACP resource_link ingestion rejects outside workspace and accepts inside workspace
    artifact = workspace / ".muse_artifacts" / "s1" / "成品.docx"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_bytes(b"PK\x03\x04docx-bytes")
    ingested = await ingest_acp_resource_file(
        service,
        session_id,
        {"type": "resource_link", "uri": artifact.as_uri(), "name": "成品.docx", "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
    )
    assert ingested["name"] == "成品.docx"
    assert file_service.store.path(ingested["file_ref"]).read_bytes() == b"PK\x03\x04docx-bytes"

    with pytest.raises(ValueError, match="工作目录"):
        await ingest_acp_resource_file(service, session_id, {"type": "resource_link", "uri": outside.as_uri(), "name": "secret.txt"})


@pytest.mark.asyncio
async def test_agent_talk_tool_passes_files_both_directions(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    file_service = _make_file_service(tmp_path)
    session_id = "group-file-chat"
    runtime, _ = _patch_chat_env(monkeypatch, tmp_path, session_id, file_service)
    workspace = tmp_path / "agent_ws"
    workspace.mkdir()

    enqueued: List[Dict[str, Any]] = []

    class _FakeAgent:
        host_delivers_reply = False

        async def enqueue(self, text: str, images=(), *, reply_to: str = "", files=()) -> str:
            enqueued.append({"text": text, "reply_to": reply_to, "files": list(files)})
            return "task-1"

        def note_agent_relay(self, target: str) -> None:
            pass

    fake_agent = _FakeAgent()
    service = SimpleNamespace(
        workspace=workspace,
        agent_id="agent:main",
        name="麦麦的 Agent",
        relay_tool="agent_talk",
        relay_kind="agent_relay",
        paused=False,
        error="",
        config=AgentConfig(enabled=True, allow_groups=["qq:902106123"]),
        require_agent=lambda: fake_agent,
        require_owner=lambda sid: None,
    )
    provider = AgentToolProvider(service)

    # Chat -> Agent with file_ref
    src_asset = await file_service.create(session_id, "名单.csv", b"a,b\n1,2\n", "text/csv")
    chat_ctx = ToolExecutionContext(session_id=session_id, platform="qq", group_id="902106123", is_group_chat=True)
    res_out = await provider.invoke(
        ToolInvocation("agent_talk", {"text": "帮我分析这份名单", "files": [src_asset.file_ref]}),
        chat_ctx,
    )
    assert res_out.success, res_out.error_message
    assert len(enqueued) == 1
    assert enqueued[0]["files"][0]["file_ref"] == src_asset.file_ref
    assert Path(enqueued[0]["files"][0]["path"]).read_bytes() == b"a,b\n1,2\n"

    # Agent -> Chat with data URI file
    agent_ctx = ToolExecutionContext(session_id="agent:main")
    b64 = base64.b64encode(b"final summary bytes").decode("ascii")
    res_in = await provider.invoke(
        ToolInvocation(
            "agent_talk",
            {"target": session_id, "text": "做好了，见附件", "files": [f"data:text/plain;name=汇总.txt;base64,{b64}"]},
        ),
        agent_ctx,
    )
    assert res_in.success, res_in.error_message
    assert len(runtime.tasks) == 1
    delivered_text = runtime.tasks[0]["text"]
    assert "files_send(file_ref=...)" in delivered_text
    assert "汇总.txt" in delivered_text
    reg_ref = res_in.structured_content["files"][0]["file_ref"]
    assert file_service.store.path(reg_ref).read_bytes() == b"final summary bytes"


@pytest.mark.asyncio
async def test_e2e_maibot_acp_with_real_museai_acp_mock_bidirectional_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Spawn real `/root/seren/museai-acp/.venv/bin/museai-acp --mock` in cloud_muse mode and verify full round-trip."""
    muse_bin = Path("/root/seren/museai-acp/.venv/bin/museai-acp")
    if not muse_bin.is_file():
        pytest.skip("museai-acp venv not installed on this machine")

    file_service = _make_file_service(tmp_path)
    session_id = "group-e2e-files"
    runtime, _ = _patch_chat_env(monkeypatch, tmp_path, session_id, file_service)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    root = tmp_path / "agent_root"
    root.mkdir()

    cfg = AgentConfig(
        enabled=True,
        connection="custom",
        reply_delivery="hybrid",
        session_scope="per_chat",
        acp_command=str(muse_bin),
        acp_args=["--mock"],
        acp_cwd=str(workspace),
        acp_timeout=30.0,
        acp_turn_timeout=60,
        acp_env={
            "MUSEAI_MODE": "cloud_muse",
            "MUSEAI_APPROVAL_MODE": "read_only",
            "MUSEAI_PERSIST_SESSIONS": "0",
            "MUSEAI_PROJECT_INSTRUCTIONS": "false",
            "MUSEAI_WARM_POOL_SIZE": "0",
            "MUSEAI_ALLOW_OUTSIDE_CWD": "false",
            "HOME": str(tmp_path / "empty_home"),
        },
        allow_groups=["qq:902106123"],
    )
    (tmp_path / "empty_home").mkdir()

    service = SimpleNamespace(
        config=cfg,
        root=root,
        workspace=workspace,
        agent_id="agent:main",
        name="麦麦的 Agent",
        relay_tool="agent_talk",
        relay_kind="agent_relay",
        paused=False,
        error="",
        _closing=False,
        _wake=SimpleNamespace(set=lambda: None),
        policy=lambda: "ACP test policy",
        context=lambda: _async_val("ACP test context\n"),
        resume_after_error=lambda: _async_val(None),
    )
    agent = AcpAgent(service)
    service.require_agent = lambda: agent

    try:
        # Step 1: Register an incoming QQ group file into FileService
        in_asset = await file_service.create(session_id, "需求说明.pdf", b"%PDF-1.7-fake-group-file", "application/pdf")

        # Step 2: Planner calls messaging.tell(files=[file_ref]) -> stages & enqueues into AcpAgent
        receipt = await messaging.tell(
            service,
            session_id,
            "读取附件并 MAKE_FILE:最终方案.txt|方案已完成:ok",
            files=[in_asset.file_ref],
        )
        assert receipt["delivered"] is True
        assert receipt["files"][0]["name"] == "需求说明.pdf"

        # Step 3: Run one real ACP turn against museai-acp --mock
        await agent.run_turn()

        # Step 4: Verify Planner received the reply AND registered output file_ref ready for files_send
        assert len(runtime.tasks) == 1
        body = runtime.tasks[0]["text"]
        assert "files_send(file_ref=...)" in body
        json_line = body.splitlines()[-1]
        payload = json.loads(json_line)
        assert "最终方案.txt" in payload["text"]
        assert len(payload["files"]) == 1
        out_info = payload["files"][0]
        assert out_info["name"] == "最终方案.txt"
        out_blob = file_service.store.path(out_info["file_ref"])
        assert out_blob.read_text(encoding="utf-8") == "方案已完成:ok"
    finally:
        await agent.close()


async def _async_val(value: Any) -> Any:
    return value


@pytest.mark.asyncio
async def test_mcp_agent_talk_fetches_sandbox_and_workspace_cloud_files_async_batch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """Agent MCP agent_talk(files=[sandbox://..., workspace/..., oversized]) returns immediately and isolates errors."""
    muse_bin = Path("/root/seren/museai-acp/.venv/bin/museai-acp")
    if not muse_bin.is_file():
        pytest.skip("museai-acp venv not installed on this machine")

    from src.agent import messaging

    file_service = _make_file_service(tmp_path)
    session_id = "group-sandbox-fetch"
    runtime, _ = _patch_chat_env(monkeypatch, tmp_path, session_id, file_service)
    workspace = tmp_path / "agent_ws"
    workspace.mkdir()

    mock_sandbox = tmp_path / "mock_sandbox"
    t1 = mock_sandbox / "workspace" / "ep" / "01 第一首.m4a"
    t2 = mock_sandbox / "workspace" / "ep" / "02 第二首.m4a"
    missing = "sandbox://workspace/ep/missing.zip"
    t1.parent.mkdir(parents=True)
    t1.write_bytes(b"TRACK-1-DATA")
    t2.write_bytes(b"TRACK-2-DATA")

    noted: list[str] = []

    class _FakeAgent:
        host_delivers_reply = False

        def note_agent_relay(self, target: str) -> None:
            noted.append(target)

    cfg = AgentConfig(
        enabled=True,
        connection="custom",
        acp_command=str(muse_bin),
        acp_cwd=str(workspace),
        acp_env={"MUSEAI_MOCK_SANDBOX_DIR": str(mock_sandbox)},
        allow_groups=["qq:902106123"],
    )
    service = SimpleNamespace(
        workspace=workspace,
        agent_id="agent:main",
        name="麦麦的 Agent",
        relay_tool="agent_talk",
        relay_kind="agent_relay",
        paused=False,
        error="",
        config=cfg,
        require_agent=lambda: _FakeAgent(),
        require_owner=lambda sid: None,
    )
    provider = AgentToolProvider(service)
    agent_ctx = ToolExecutionContext(session_id="agent:main")

    res = await provider.invoke(
        ToolInvocation(
            "agent_talk",
            {
                "target": session_id,
                "text": "两首歌都下好了，zip 不存在",
                "files": [
                    "sandbox://workspace/ep/01 第一首.m4a",
                    "workspace/ep/02 第二首.m4a",
                    missing,
                ],
            },
        ),
        agent_ctx,
    )
    assert res.success, res.error_message
    sc = res.structured_content
    assert sc["delivered"] is True
    assert sc["async_files"] is True
    assert sc["queued_files"] == 3
    assert noted == [session_id]

    await messaging.wait_background_relays()

    assert len(runtime.tasks) == 1
    task_text = runtime.tasks[0]["text"]
    assert "files_send(file_ref=...)" in task_text
    assert "01 第一首.m4a" in task_text
    assert "02 第二首.m4a" in task_text
    assert "以下附件拉取失败" in task_text
    assert "missing.zip" in task_text
    assert "回复器看不到本条传话正文" in task_text

    prefix = "附件文件（已登记到当前聊天，如需发送给用户请直接调用 files_send(file_ref=...)）："
    files_line = next(line for line in task_text.splitlines() if line.startswith(prefix))
    registered = json.loads(files_line[len(prefix) :])
    by_name = {item["name"]: item for item in registered}
    assert set(by_name.keys()) == {"01 第一首.m4a", "02 第二首.m4a"}
    assert file_service.store.path(by_name["01 第一首.m4a"]["file_ref"]).read_bytes() == b"TRACK-1-DATA"
    assert file_service.store.path(by_name["02 第二首.m4a"]["file_ref"]).read_bytes() == b"TRACK-2-DATA"


@pytest.mark.asyncio
async def test_mcp_agent_talk_rejects_self_target_and_bad_refs_synchronously(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from src.agent import messaging

    file_service = _make_file_service(tmp_path)
    session_id = "group-guard-check"
    runtime, _ = _patch_chat_env(monkeypatch, tmp_path, session_id, file_service)
    workspace = tmp_path / "agent_ws"
    workspace.mkdir()

    class _FakeAgent:
        host_delivers_reply = False

    cfg = AgentConfig(
        enabled=True,
        connection="custom",
        acp_command="/bin/echo",
        acp_cwd=str(workspace),
        allow_groups=["qq:902106123"],
    )
    service = SimpleNamespace(
        workspace=workspace,
        agent_id="__maibot_agent__",
        name="麦麦的 Agent",
        relay_tool="agent_talk",
        relay_kind="agent_relay",
        paused=False,
        error="",
        config=cfg,
        require_agent=lambda: _FakeAgent(),
        require_owner=lambda sid: None,
    )
    provider = AgentToolProvider(service)
    agent_ctx = ToolExecutionContext(session_id="__maibot_agent__")

    # 1. Self target rejected with clear hint
    bad_target = await provider.invoke(
        ToolInvocation("agent_talk", {"target": "__maibot_agent__", "text": "hello"}),
        agent_ctx,
    )
    assert not bad_target.success
    assert "不要" in bad_target.error_message or "不能留空或填 __maibot_agent__" in bad_target.error_message

    # 2. Traversal in sandbox:// rejected synchronously
    bad_sandbox = await provider.invoke(
        ToolInvocation(
            "agent_talk",
            {"target": session_id, "text": "hi", "files": ["sandbox://workspace/../secret.txt"]},
        ),
        agent_ctx,
    )
    assert not bad_sandbox.success
    assert "上级目录跳转" in bad_sandbox.error_message

    # 3. Private IP SSRF rejected synchronously
    bad_ssrf = await provider.invoke(
        ToolInvocation(
            "agent_talk",
            {"target": session_id, "text": "hi", "files": ["http://127.0.0.1:8080/secret.bin"]},
        ),
        agent_ctx,
    )
    assert not bad_ssrf.success
    assert len(runtime.tasks) == 0

    # 4. deliver_host_reply includes replyer isolation hint
    await messaging.deliver_host_reply(service, session_id, "task-1", "https://example.com/ok")
    assert len(runtime.tasks) == 1
    assert "回复器看不到本条传话正文" in runtime.tasks[0]["text"]


def test_reasoning_engine_allows_same_batch_agent_talk_after_reply_wait():
    """Verify reasoning_engine.py skips ordinary tools after reply_pause but allows agent_talk."""
    src = Path("/root/seren/rdev-Maibot/src/maisaka/reasoning_engine.py").read_text(encoding="utf-8")
    assert 'allow_after_reply_pause = invocation.tool_name == "agent_talk"' in src
    assert "if reply_pause and not allow_after_reply_pause:" in src
