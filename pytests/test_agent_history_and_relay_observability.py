"""验证历史 rollout.jsonl scope 回填与 agent_talk 回传历史落盘。"""

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import json
import pytest

from src.agent import messaging
from src.agent.acp_agent import AcpAgent
from src.agent.config import AgentConfig
from src.agent.history import AgentHistory
from src.agent.service import AgentService
from src.agent.tracker import DIRECT_SCOPE_KEY, SHARED_SCOPE_KEY
from src.chat.message_receive.chat_manager import chat_manager
from src.common.data_models.message_component_data_model import ImageComponent


def _make_service(tmp_path: Path, *, session_scope: str = "per_chat") -> AgentService:
    data_dir = tmp_path / "agent_data"
    ws = data_dir / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    service = AgentService()
    service.root = data_dir
    cfg = AgentConfig(
        enabled=True,
        acp_cwd=str(ws),
        session_scope=session_scope,  # type: ignore[arg-type]
        reply_delivery="hybrid",
        allow_users=[],
        allow_groups=[],
    )
    service._config_override = cfg  # type: ignore[attr-defined]
    return service


@pytest.mark.asyncio
async def test_acp_agent_load_backfills_legacy_rollout_scopes_and_incremental_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _make_service(tmp_path, session_scope="per_chat")
    monkeypatch.setattr(type(service), "config", property(lambda self: self._config_override))
    data_dir = service.root
    data_dir.mkdir(parents=True, exist_ok=True)

    # 模拟旧版 rollout.jsonl：所有记录均无 scope_key/chat_id；
    # 其中 sess-old 已从 state.json 轮换掉（靠前序 user.reply_to 推断），
    # sess-alpha 和 sess-beta 仍在 state.json 中记录，且首条历史记录早于任何 user 记录。
    legacy_records = [
        {
            "id": "step-pre-alpha",
            "time": "2026-12-09T09:00:00+08:00",
            "kind": "step",
            "items": [
                {
                    "item_type": "AssistantMessageItem",
                    "parts": [{"type": "text", "text": "早期恢复的 Alpha 回复"}],
                    "meta": {"logical_turn_id": "sess-alpha"},
                }
            ],
        },
        {
            "id": "user-alpha-1",
            "time": "2026-12-09T10:00:00+08:00",
            "kind": "user",
            "reply_to": "chat_alpha",
            "items": [
                {
                    "item_type": "UserMessageItem",
                    "parts": [{"type": "text", "text": "[传话 r1，来自 群Alpha，回复目标 chat_alpha]\n帮我查论文"}],
                    "meta": {"logical_turn_id": "u1"},
                }
            ],
        },
        {
            "id": "step-old-1",
            "time": "2026-12-09T10:00:05+08:00",
            "kind": "step",
            "items": [
                {
                    "item_type": "AssistantMessageItem",
                    "parts": [{"type": "text", "text": "第一段进度"}],
                    "meta": {"logical_turn_id": "sess-old"},
                }
            ],
        },
        {
            "id": "step-old-2",
            "time": "2026-12-09T10:00:08+08:00",
            "kind": "step",
            "items": [
                {
                    "item_type": "AssistantMessageItem",
                    "parts": [{"type": "text", "text": "第二段进度"}],
                    "meta": {"logical_turn_id": "sess-old"},
                }
            ],
        },
        {
            "id": "user-beta-1",
            "time": "2026-12-09T10:05:00+08:00",
            "kind": "user",
            "reply_to": "chat_beta",
            "items": [
                {
                    "item_type": "UserMessageItem",
                    "parts": [{"type": "text", "text": "[传话 r2，来自 群Beta，回复目标 chat_beta]\n看看日志"}],
                    "meta": {"logical_turn_id": "u2"},
                }
            ],
        },
        {
            "id": "step-beta-1",
            "time": "2026-12-09T10:05:04+08:00",
            "kind": "step",
            "items": [
                {
                    "item_type": "AssistantMessageItem",
                    "parts": [{"type": "text", "text": "已查完 Beta 日志"}],
                    "meta": {"logical_turn_id": "sess-beta"},
                }
            ],
        },
        {
            "id": "user-direct-1",
            "time": "2026-12-09T10:10:00+08:00",
            "kind": "user",
            "items": [
                {
                    "item_type": "UserMessageItem",
                    "parts": [{"type": "text", "text": "WebUI 直发消息"}],
                    "meta": {"logical_turn_id": "u3"},
                }
            ],
        },
        {
            "id": "step-direct-1",
            "time": "2026-12-09T10:10:02+08:00",
            "kind": "step",
            "items": [
                {
                    "item_type": "AssistantMessageItem",
                    "parts": [{"type": "text", "text": "收到直发"}],
                    "meta": {"logical_turn_id": "sess-direct-old"},
                }
            ],
        },
    ]
    (data_dir / "rollout.jsonl").write_text(
        "\n".join(json.dumps(rec, ensure_ascii=False) for rec in legacy_records) + "\n",
        encoding="utf-8",
    )
    (data_dir / "state.json").write_text(
        json.dumps(
            {
                "inbox": [],
                "backends": {
                    "acp": {
                        "pending": None,
                        "pending_turns": {},
                        "backend_state": {
                            "sessions": {
                                "chat_alpha": {"session_id": "sess-alpha"},
                                "chat_beta": {"session_id": "sess-beta"},
                            }
                        },
                    }
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    agent = AcpAgent(service)
    await agent.load()

    events, base_idx, next_idx, reset, gen = agent.history.snapshot_events(0)
    assert base_idx == 0
    assert next_idx == len(legacy_records)
    assert reset is False
    by_id = {ev["id"]: ev for ev in events}

    assert by_id["step-pre-alpha"]["scope_key"] == "chat_alpha"
    assert by_id["step-pre-alpha"]["chat_id"] == "chat_alpha"
    assert by_id["user-alpha-1"]["scope_key"] == "chat_alpha"
    assert by_id["step-old-1"]["scope_key"] == "chat_alpha"
    assert by_id["step-old-1"]["chat_id"] == "chat_alpha"
    assert by_id["step-old-2"]["scope_key"] == "chat_alpha"
    assert by_id["user-beta-1"]["scope_key"] == "chat_beta"
    assert by_id["step-beta-1"]["scope_key"] == "chat_beta"
    assert by_id["step-beta-1"]["chat_id"] == "chat_beta"
    assert by_id["user-direct-1"]["scope_key"] == DIRECT_SCOPE_KEY
    assert by_id["step-direct-1"]["scope_key"] == DIRECT_SCOPE_KEY

    # 增量读取 after=4 同样携带已回填的 scope_key 与 chat_id
    inc_events, _, _, inc_reset, _ = agent.history.snapshot_events(4, client_generation=gen)
    assert inc_reset is False
    assert [ev["id"] for ev in inc_events] == ["user-beta-1", "step-beta-1", "user-direct-1", "step-direct-1"]
    assert inc_events[1]["scope_key"] == "chat_beta"
    assert inc_events[1]["chat_id"] == "chat_beta"

    # shared 模式下 scope_key 归入 __shared__ 但保留原始 chat_id
    shared_hist = AgentHistory(data_dir)
    shared_hist.load()
    shared_hist.backfill_scopes(scope_resolver=lambda _cid: SHARED_SCOPE_KEY)
    shared_by_id = {ev["id"]: ev for ev in shared_hist.events(0)}
    assert shared_by_id["step-beta-1"]["scope_key"] == SHARED_SCOPE_KEY
    assert shared_by_id["step-beta-1"]["chat_id"] == "chat_beta"


@pytest.mark.asyncio
async def test_agent_talk_records_sync_and_async_outbound_relay_in_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _make_service(tmp_path, session_scope="per_chat")
    monkeypatch.setattr(type(service), "config", property(lambda self: self._config_override))
    agent = AcpAgent(service)
    await agent.load()
    service.agent = agent
    agent._open_sessions["chat_super"] = "ext-super-1"

    enqueued: List[Dict[str, Any]] = []

    class _FakeRuntime:
        def enqueue_internal_task(self, **kwargs: Any) -> Dict[str, Any]:
            enqueued.append(kwargs)
            return {"task_id": f"pt-{len(enqueued)}"}

    fake_session = SimpleNamespace(
        session_id="chat_super",
        platform="qq",
        group_id="12345",
        user_id="",
        last_active_timestamp=1000.0,
    )
    monkeypatch.setitem(chat_manager.sessions, "chat_super", fake_session)
    monkeypatch.setattr(
        chat_manager,
        "get_session_name",
        lambda sid: "超级地球" if sid == "chat_super" else "",
    )

    from src.chat.heart_flow.heartflow_manager import heartflow_manager

    async def fake_get_runtime(chat_id: str) -> _FakeRuntime:
        assert chat_id == "chat_super"
        return _FakeRuntime()

    monkeypatch.setattr(heartflow_manager, "get_or_create_heartflow_chat", fake_get_runtime)

    # 先写入一条普通流式文本，确认 agent_talk 历史记录不会与普通流式回复合并
    await agent.history.append(
        {
            "id": "stream-1",
            "time": "2026-12-10T12:00:00+08:00",
            "kind": "step",
            "scope_key": "chat_super",
            "chat_id": "chat_super",
            "items": [
                {
                    "item_type": "AssistantMessageItem",
                    "parts": [{"type": "text", "text": "正在发往超级地球"}],
                    "meta": {"logical_turn_id": "ext-super-1"},
                }
            ],
        },
        stream_key="ext-super-1:assistant",
    )

    # 1. 同步路径 agent_talk
    sync_resp = await messaging.tell(
        service,
        service.agent_id,
        "完整调研结论：\n- 第一条\n- 第二条",
        target="chat_super",
    )
    assert sync_resp["delivered"] is True

    # 2. 异步沙箱附件路径 agent_talk
    async def fake_should_async_files(_svc: Any, _files: Any) -> bool:
        return True

    async def fake_should_async_images(_svc: Any, _imgs: Any) -> bool:
        return False

    async def fake_prevalidate_files(_svc: Any, _files: Any) -> None:
        return None

    async def fake_fetch_batch(_svc: Any, refs: Any, _cap: int) -> List[Dict[str, Any]]:
        return [{"ok": True, "bytes": b"hello", "name": "report.md"} for _ in refs]

    async def fake_resolve_files_partial(_svc: Any, _target: str, _files: Any, **_kw: Any):
        return (
            [{"file_ref": "f-1", "name": "report.md", "mime_type": "text/markdown", "size": 5}],
            [],
        )

    async def fake_resolve_images_partial(_svc: Any, _caller: str, _imgs: Any, **_kw: Any):
        return (
            [ImageComponent(binary_hash="h1", binary_data=b"png")],
            [{"name": "chart.png", "ref": "sandbox://workspace/chart.png"}],
            [],
        )

    monkeypatch.setattr("src.agent.files.should_fetch_inbound_files_async", fake_should_async_files)
    monkeypatch.setattr("src.agent.images.should_fetch_inbound_images_async", fake_should_async_images)
    monkeypatch.setattr("src.agent.files.prevalidate_inbound_files", fake_prevalidate_files)
    monkeypatch.setattr("src.agent.files.classify_sandbox_ref_sync", lambda _svc, ref: ref)
    monkeypatch.setattr("src.agent.files.fetch_sandbox_files_batch", fake_fetch_batch)
    monkeypatch.setattr("src.agent.files.resolve_inbound_files_partial", fake_resolve_files_partial)
    monkeypatch.setattr("src.agent.images.resolve_images_partial", fake_resolve_images_partial)

    async_resp = await messaging.tell(
        service,
        service.agent_id,
        "报告与图表已准备好",
        target="chat_super",
        files=["sandbox://workspace/report.md"],
        images=["sandbox://workspace/chart.png"],
    )
    assert async_resp["delivered"] is True
    await messaging.wait_background_relays()
    await agent.history.flush()

    events = agent.history.events(0)
    assert len(events) == 3
    assert events[0]["id"] == "stream-1"

    sync_ev = events[1]
    assert sync_ev["id"] == f"relay-{sync_resp['relay_id']}"
    assert sync_ev["scope_key"] == "chat_super"
    assert sync_ev["chat_id"] == "chat_super"
    assert sync_ev["items"][0]["display_kind"] == "agent_relay"
    assert sync_ev["items"][0]["relay_target_name"] == "超级地球"
    assert sync_ev["items"][0]["parts"][0]["text"] == "完整调研结论：\n- 第一条\n- 第二条"

    async_ev = events[2]
    assert async_ev["id"] == f"relay-{async_resp['relay_id']}"
    assert async_ev["scope_key"] == "chat_super"
    assert async_ev["items"][0]["display_kind"] == "agent_relay"
    assert async_ev["items"][0]["relay_files"] == [
        {"file_ref": "f-1", "name": "report.md", "mime_type": "text/markdown", "size": 5}
    ]
    assert async_ev["items"][0]["relay_images"] == [{"name": "chart.png", "ref": "sandbox://workspace/chart.png"}]
