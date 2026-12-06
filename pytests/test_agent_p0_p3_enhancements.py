"""Offline regression tests for ACP P0-P3: hybrid fallback, per-chat sessions, turn timeout, ACL & reverse images."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import sys
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from src.agent import images as images_module
from src.agent import messaging
from src.agent.acp_agent import AcpAgent, AgentTurnError, select_same_origin_batch
from src.agent.config import AgentConfig
from src.agent.provider import AgentToolProvider
from src.chat.heart_flow import heartflow_manager as heartflow_module
from src.common.data_models.message_component_data_model import ImageComponent
from src.core.tooling import ToolAvailabilityContext, ToolExecutionContext, ToolInvocation
from src.maisaka.runtime import MaisakaHeartFlowChatting


MULTISESSION_PEER = r"""
import json
import sys
import urllib.request
import uuid

mcp_info = {}
open_sessions = set()
closed_sessions = []
held_id = None
held_session = None
image_cap = ("--no-image" not in sys.argv)

def emit(data):
    print(json.dumps({"jsonrpc": "2.0", **data}), flush=True)

def chunk(session_id, text):
    emit({
        "method": "session/update",
        "params": {
            "sessionId": session_id,
            "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": text},
            },
        },
    })

def call_mcp_talk(sid, target, text):
    mount = mcp_info[sid]
    headers = {h["name"]: h["value"] for h in mount.get("headers", [])}
    headers["Content-Type"] = "application/json"
    headers["Accept"] = "application/json, text/event-stream"
    payload = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "agent_talk",
            "arguments": {"target": target, "text": text},
        },
    }).encode("utf-8")
    req = urllib.request.Request(mount["url"], data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))

for line in sys.stdin:
    m = json.loads(line)
    method = m["method"]
    params = m.get("params", {})
    if method == "initialize":
        emit({
            "id": m["id"],
            "result": {
                "protocolVersion": 1,
                "agentCapabilities": {
                    "sessionCapabilities": {"close": {}},
                    "mcpCapabilities": {"http": True},
                    "promptCapabilities": {"image": image_cap},
                },
            },
        })
    elif method == "session/new":
        sid = "sess-" + uuid.uuid4().hex[:8]
        open_sessions.add(sid)
        if params.get("mcpServers"):
            mcp_info[sid] = params["mcpServers"][0]
        emit({"id": m["id"], "result": {"sessionId": sid}})
    elif method == "session/prompt":
        sid = params["sessionId"]
        assert sid in open_sessions
        texts = [p["text"] for p in params["prompt"] if p["type"] == "text"]
        joined = "\n".join(texts)
        has_policy = any("ACP" in t or "manual policy" in t for t in texts)
        last_text = texts[-1]
        if "HANG_FOREVER" in last_text:
            held_id = m["id"]
            held_session = sid
            chunk(sid, "partial before timeout")
            continue
        if "CALL_TOOL_SELF:" in last_text:
            target = last_text.split("CALL_TOOL_SELF:", 1)[1].splitlines()[0].strip()
            call_mcp_talk(sid, target, f"via_tool:{sid}")
            chunk(sid, f"duplicate_if_not_suppressed:{sid}")
            emit({"id": m["id"], "result": {"stopReason": "end_turn"}})
            continue
        chunk(sid, f"sid={sid}|policy={int(has_policy)}|closed={','.join(closed_sessions)}|body={last_text}")
        emit({"id": m["id"], "result": {"stopReason": "end_turn"}})
    elif method == "session/cancel":
        assert params["sessionId"] == held_session
        emit({"id": held_id, "result": {"stopReason": "cancelled"}})
    elif method == "session/close":
        sid = params["sessionId"]
        open_sessions.discard(sid)
        closed_sessions.append(sid)
        emit({"id": m["id"], "result": {}})
    else:
        raise AssertionError(f"unexpected method {method}")
"""


class DummyChatRuntime:
    def __init__(self) -> None:
        self._focus_group = None
        self._chat_history = []
        self.wakes = []

    enqueue_internal_task = MaisakaHeartFlowChatting.enqueue_internal_task

    def _prepare_task_enqueue(self, task_id: str) -> str:
        return task_id

    def _arm_forced_turn_state(self, *, message_id: str, reason: str) -> None:
        self.forced_target = message_id

    def _queue_proactive_turn(self, trigger: str) -> None:
        assert self.forced_target == trigger
        self.wakes.append(trigger)

    def _collect_sent_image_components(self, components):
        return [c for c in components if isinstance(c, ImageComponent)]


def _make_png_bytes() -> bytes:
    img = Image.new("RGB", (16, 16), color=(64, 128, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def env_setup(tmp_path, monkeypatch):
    peer_script = tmp_path / "multisession_peer.py"
    peer_script.write_text(MULTISESSION_PEER, encoding="utf-8")

    sessions_meta = {
        "private-ok": SimpleNamespace(
            session_id="private-ok", platform="qq", user_id="768295235", group_id=None, last_active_timestamp=300
        ),
        "private-blocked": SimpleNamespace(
            session_id="private-blocked", platform="qq", user_id="888888", group_id=None, last_active_timestamp=400
        ),
        "group-ok": SimpleNamespace(
            session_id="group-ok", platform="qq", user_id=None, group_id="902106123", last_active_timestamp=200
        ),
        "group-ok-2": SimpleNamespace(
            session_id="group-ok-2", platform="qq", user_id=None, group_id="175309130", last_active_timestamp=150
        ),
        "group-blocked": SimpleNamespace(
            session_id="group-blocked", platform="qq", user_id=None, group_id="999999", last_active_timestamp=500
        ),
    }
    streams = {key: DummyChatRuntime() for key in sessions_meta}

    async def chat_for(target: str):
        return streams[target]

    monkeypatch.setattr(
        messaging,
        "chat_manager",
        SimpleNamespace(sessions=sessions_meta, get_session_name=lambda key: f"name:{key}"),
    )
    monkeypatch.setattr(heartflow_module.heartflow_manager, "get_or_create_heartflow_chat", chat_for)

    def build(*, reply_delivery="hybrid", extra_args=(), turn_timeout=5.0, max_sessions=8, with_acl=False):
        async def noop():
            pass

        async def context():
            return "env-context"

        cfg = AgentConfig(
            enabled=True,
            connection="custom",
            acp_command=sys.executable,
            acp_args=[str(peer_script), *extra_args],
            acp_timeout=5.0,
            acp_turn_timeout=turn_timeout,
            reply_delivery=reply_delivery,
            session_scope="per_chat",
            max_chat_sessions=max_sessions,
            allow_users=["qq:768295235"] if with_acl else [],
            allow_groups=["qq:902106123", "qq:175309130"] if with_acl else [],
        )
        ws = tmp_path / "workspace"
        ws.mkdir(exist_ok=True)
        service = SimpleNamespace(
            config=cfg,
            root=tmp_path,
            workspace=ws,
            name="Seren Agent",
            agent_id="__agent__",
            relay_kind="agent_relay",
            relay_tool="agent_talk",
            paused=False,
            error="",
            _closing=False,
            _wake=asyncio.Event(),
            resume_after_error=noop,
            policy=lambda: "manual policy",
            context=context,
            status=lambda: {"enabled": True},
        )
        agent = AcpAgent(service)
        service.require_agent = lambda: agent
        service.require_owner = lambda sid: (_ for _ in ()).throw(PermissionError("not owner")) if sid != "__agent__" else None
        service.image_path = lambda ref: (ws / ref).resolve()
        return agent, service, streams

    return build


def test_select_same_origin_batch_never_mixes_chats():
    inbox = [
        {"id": "1", "reply_to": "private-ok"},
        {"id": "2", "reply_to": "private-ok"},
        {"id": "3", "reply_to": "group-ok"},
        {"id": "4", "reply_to": "private-ok"},
    ]
    batch = select_same_origin_batch(inbox, isolated=False)
    assert [r["id"] for r in batch] == ["1", "2"]


@pytest.mark.asyncio
async def test_p0_hybrid_fallback_and_no_duplicate_when_tool_used(env_setup):
    agent, service, streams = env_setup(reply_delivery="hybrid")
    try:
        # 1) Agent does NOT call agent_talk -> host fallback delivers output automatically.
        await messaging.tell(service, "private-ok", "summarize paper")
        await agent.run_turn()
        assert len(streams["private-ok"]._chat_history) == 1
        assert "summarize paper" in streams["private-ok"]._chat_history[0].visible_text

        # 2) Agent DOES call agent_talk to private-ok -> host fallback suppresses duplicate!
        await messaging.tell(service, "private-ok", "CALL_TOOL_SELF:private-ok")
        await agent.run_turn()
        assert len(streams["private-ok"]._chat_history) == 2
        second_msg = streams["private-ok"]._chat_history[1].visible_text
        assert "via_tool:" in second_msg
        assert "duplicate_if_not_suppressed" not in second_msg
    finally:
        await agent.close()


@pytest.mark.asyncio
async def test_p1_per_chat_session_isolation_reuse_and_lru_eviction(env_setup):
    agent, service, streams = env_setup(reply_delivery="hybrid", max_sessions=2)
    try:
        await messaging.tell(service, "private-ok", "msg-A1")
        await messaging.tell(service, "private-ok", "msg-A2")
        await messaging.tell(service, "group-ok", "msg-B1")
        await messaging.tell(service, "private-ok", "msg-A3")

        # Turn 1: consumes private-ok (A1 + A2 coalesced), opens sess_A with policy=1
        await agent.run_turn()
        assert len(agent.inbox) == 2
        out_a1 = json.loads(streams["private-ok"]._chat_history[0].visible_text.split("\n", 1)[1])["text"]
        sid_a = out_a1.split("|", 1)[0].split("=", 1)[1]
        assert "|policy=1|" in out_a1

        # Turn 2: consumes group-ok (B1), opens distinct sess_B with policy=1
        await agent.run_turn()
        assert len(agent.inbox) == 1
        out_b1 = json.loads(streams["group-ok"]._chat_history[0].visible_text.split("\n", 1)[1])["text"]
        sid_b = out_b1.split("|", 1)[0].split("=", 1)[1]
        assert sid_b != sid_a
        assert "|policy=1|" in out_b1

        # Turn 3: consumes private-ok (A3), reuses sess_A with policy=0 (already synced!)
        await agent.run_turn()
        assert not agent.inbox
        out_a2 = json.loads(streams["private-ok"]._chat_history[1].visible_text.split("\n", 1)[1])["text"]
        assert out_a2.startswith(f"sid={sid_a}|policy=0|")

        # Turn 4: 3rd chat group-ok-2 triggers LRU eviction of group-ok (sid_b, least recently used)
        await messaging.tell(service, "group-ok-2", "msg-C1")
        await agent.run_turn()
        out_c1 = json.loads(streams["group-ok-2"]._chat_history[0].visible_text.split("\n", 1)[1])["text"]
        assert f"closed={sid_b}" in out_c1
    finally:
        await agent.close()


@pytest.mark.asyncio
async def test_p2_turn_timeout_and_capability_mismatch_do_not_wedge_queue(env_setup):
    agent, service, streams = env_setup(reply_delivery="hybrid", extra_args=("--no-image",), turn_timeout=0.35)
    try:
        # 1) Image sent to peer without image capability fails ONLY that task via AgentTurnError
        png = _make_png_bytes()
        img_comp = ImageComponent(binary_hash="", binary_data=png)
        bad_task = await agent.enqueue("look at image", [img_comp], reply_to="private-ok")
        await messaging.tell(service, "group-ok", "normal question")

        with pytest.raises(AgentTurnError, match="未声明图片输入能力") as exc_info:
            await agent.run_turn()
        assert exc_info.value.reply_targets == {"private-ok": [bad_task]}
        # Queue moved past bad_task; group-ok still runs cleanly!
        await agent.run_turn()
        assert len(streams["group-ok"]._chat_history) == 1

        # 2) Hung turn triggers acp_turn_timeout, cancels prompt, and raises AgentTurnError
        hung_receipt = await messaging.tell(service, "private-ok", "HANG_FOREVER")
        with pytest.raises(AgentTurnError, match="超时") as timeout_exc:
            await agent.run_turn()
        assert timeout_exc.value.reply_targets == {"private-ok": [hung_receipt["task_id"]]}
        assert agent.backend_state["stop_reason"] == "timeout"
        assert agent.pending is None
        assert not streams["private-ok"]._chat_history
    finally:
        await agent.close()


@pytest.mark.asyncio
async def test_p3_mcp_allowlist_recent_window_and_reverse_images(env_setup, monkeypatch):
    agent, service, streams = env_setup(reply_delivery="hybrid", with_acl=True)
    provider = AgentToolProvider(service)
    agent_ctx = ToolExecutionContext(session_id="__agent__")

    # 1) agent_chats filters out unauthorized private-blocked and group-blocked
    chats_res = await provider.invoke(ToolInvocation("agent_chats", {}), agent_ctx)
    assert chats_res.success
    visible_ids = [c["session_id"] for c in chats_res.structured_content["chats"]]
    assert visible_ids == ["private-ok", "group-ok", "group-ok-2"]

    # 2) agent_recent enforces allowlist, clamps limit=0 -> 200, and passes since_hours window
    captured_query = {}

    def fake_get_msgs(chat_id, start_time, end_time, limit=0, **kwargs):
        captured_query.update(chat_id=chat_id, start_time=start_time, end_time=end_time, limit=limit)
        return []

    monkeypatch.setattr("src.services.message_service.get_messages_by_time_in_chat", fake_get_msgs)
    monkeypatch.setattr("src.services.message_service.build_readable_messages", lambda msgs: "filtered-digest")

    denied_recent = await provider.invoke(
        ToolInvocation("agent_recent", {"target": "group-blocked", "limit": 20}), agent_ctx
    )
    assert not denied_recent.success and "白名单" in denied_recent.error_message

    ok_recent = await provider.invoke(
        ToolInvocation("agent_recent", {"target": "group-ok", "limit": 0, "since_hours": 24}), agent_ctx
    )
    assert ok_recent.success
    assert ok_recent.structured_content["limit"] == 200
    assert ok_recent.structured_content["since_hours"] == 24.0
    assert captured_query["limit"] == 200
    assert 23.9 * 3600 <= (captured_query["end_time"] - captured_query["start_time"]) <= 24.1 * 3600

    # 3) agent_talk from Agent enforces allowlist AND supports data:image/...;base64 reverse image
    denied_talk = await provider.invoke(
        ToolInvocation("agent_talk", {"target": "private-blocked", "text": "leak"}), agent_ctx
    )
    assert not denied_talk.success and "白名单" in denied_talk.error_message

    png_b64 = base64.b64encode(_make_png_bytes()).decode("ascii")
    data_uri = f"data:image/png;base64,{png_b64}"
    ok_talk = await provider.invoke(
        ToolInvocation("agent_talk", {"target": "private-ok", "text": "here is chart", "images": [data_uri]}),
        agent_ctx,
    )
    assert ok_talk.success
    assert len(ok_talk.structured_content["images"]) == 1
    delivered_msg = streams["private-ok"]._chat_history[-1]
    assert any(isinstance(c, ImageComponent) for c in delivered_msg.raw_message.components)

    # 4) SSRF guard blocks loopback/private/http URLs
    for unsafe_url in ("http://example.com/a.png", "https://127.0.0.1/a.png"):
        bad_img = await provider.invoke(
            ToolInvocation("agent_talk", {"target": "private-ok", "text": "bad", "images": [unsafe_url]}),
            agent_ctx,
        )
        assert not bad_img.success

    # 5) relay_images TTL cleanup removes expired files while keeping fresh ones
    relay_dir = service.workspace / "relay_images"
    stale_file = relay_dir / ("0" * 64 + ".png")
    stale_file.write_bytes(_make_png_bytes())
    old_mtime = time.time() - (8 * 86400)
    os.utime(stale_file, (old_mtime, old_mtime))
    removed = images_module._prune_relay_images(relay_dir, now=time.time())
    assert removed == 1
    assert not stale_file.exists()

    # 6) Tool description carries the unhandled-task delegation mandate
    chat_tools = await provider.list_tools(
        ToolAvailabilityContext(session_id="private-ok", platform="qq", user_id="768295235", is_group_chat=False)
    )
    talk_spec = next(t for t in chat_tools if t.name == "agent_talk")
    assert talk_spec.metadata["visibility"] == "visible"
    assert "无法明确直接解决" in talk_spec.description
    assert "msg_id" in talk_spec.parameters_schema["properties"]["images"]["description"]

    await agent.close()
