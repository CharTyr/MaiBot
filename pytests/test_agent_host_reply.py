"""Exercise host delivery with the real ACP/stdio reader and a local fake peer."""

import asyncio
import json
import sys
from types import SimpleNamespace

import pytest

from src.agent import messaging
from src.agent.acp_agent import AcpAgent, AgentTurnError
from src.agent.config import AgentConfig
from src.chat.heart_flow import heartflow_manager as heartflow_module
from src.maisaka.runtime import MaisakaHeartFlowChatting


PEER = r'''
import json
import sys
import uuid

legacy = len(sys.argv) > 1
session = str(uuid.uuid4())
held = None

def emit(data):
    print(json.dumps({"jsonrpc": "2.0", **data}), flush=True)

def chunk(text, kind="agent_message_chunk", session_id=session):
    emit({"method": "session/update", "params": {"sessionId": session_id,
          "update": {"sessionUpdate": kind, "content": {"type": "text", "text": text}}}})

for line in sys.stdin:
    m = json.loads(line)
    method = m["method"]
    params = m.get("params", {})
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {
            "sessionCapabilities": {"close": {}}, "mcpCapabilities": {"http": legacy},
        }}
    elif method == "session/new":
        assert len(params["mcpServers"]) == int(legacy)
        result = {"sessionId": session}
    elif method == "session/prompt":
        assert params["sessionId"] == session
        p = params["prompt"]
        assert len(p) == (3 if legacy else 2), p
        if not legacy:
            assert p[0]["text"].startswith("下面是本轮委派任务")
        text = p[-1]["text"]
        chunk("private reasoning", "agent_thought_chunk")
        chunk("incorrect session output", session_id="not-this-session")
        if text == "hold":
            chunk("unfinished")
            held = m["id"]
            continue
        if text != "empty":
            chunk(f"{session}:")
            chunk(" " + text + "\ncontinued")
        if text == "rpc_error":
            emit({"id": m["id"], "error": {"code": -32603, "message": "test failure"}})
            continue
        result = {"stopReason": "cancelled" if text == "cancelled" else "end_turn"}
    elif method == "session/cancel":
        assert params["sessionId"] == session
        emit({"id": held, "result": {"stopReason": "cancelled"}})
        continue
    elif method == "session/close":
        assert params["sessionId"] == session
        result = {}
    else:
        raise AssertionError(method)
    emit({"id": m["id"], "result": result})
'''


class ChatRuntime:
    def __init__(self):
        self._focus_group = None
        self._chat_history = []
        self.wakes = []

    enqueue_internal_task = MaisakaHeartFlowChatting.enqueue_internal_task

    def _prepare_task_enqueue(self, task_id):
        return task_id

    def _arm_forced_turn_state(self, *, message_id, reason):
        self.forced_target = message_id

    def _queue_proactive_turn(self, trigger):
        assert self.forced_target == trigger
        self.wakes.append(trigger)

    @property
    def received(self):
        assert [item.message_id for item in self._chat_history] == self.wakes
        return self._chat_history


@pytest.fixture
def run_setup(tmp_path, monkeypatch):
    script = tmp_path / "peer.py"
    script.write_text(PEER)
    streams = {key: ChatRuntime() for key in ("private-A", "group-B")}

    async def chat_for(target):
        return streams[target]

    monkeypatch.setattr(messaging, "chat_manager", SimpleNamespace(
        sessions={key: object() for key in streams}, get_session_name=lambda key: key,
    ))
    monkeypatch.setattr(heartflow_module.heartflow_manager, "get_or_create_heartflow_chat", chat_for)

    def setup(*, manual=False):
        async def noop():
            pass

        async def context():
            return "environment"

        config = AgentConfig(enabled=True, connection="custom", acp_command=sys.executable,
                             acp_args=[str(script), *(["legacy"] if manual else [])], acp_timeout=5,
                             reply_delivery="agent_tool" if manual else "host")
        service = SimpleNamespace(config=config, root=tmp_path, workspace=tmp_path / "workspace",
                                  name="Fake Agent", agent_id="__agent__", relay_kind="agent_relay",
                                  relay_tool="agent_talk", paused=False, _closing=False,
                                  _wake=asyncio.Event(), resume_after_error=noop,
                                  policy=lambda: "manual policy", context=context)
        agent = AcpAgent(service)
        service.require_agent = lambda: agent
        return agent, streams
    return setup


def result(event):
    assert event.source_kind == "agent_relay"
    return json.loads(event.visible_text.split("\n", 1)[1])


@pytest.mark.asyncio
async def test_interleaved_results_go_only_to_original_chat(run_setup):
    agent, streams = run_setup()
    # A stale manual-mode session must never be inherited by host-mode tasks.
    agent.backend_state.update(session_id="stale", policy="old")
    replies = []
    for target, text in (("private-A", "one"), ("group-B", "two"), ("private-A", "three")):
        r = await messaging.tell(agent.service, target, text)
        replies.append(r["task_id"])
        assert r["queued"]
    assert not any(s.received for s in streams.values())
    for _ in replies:
        await agent.run_turn()
        assert agent.connection is None and agent.pending is None
    private = [result(e) for e in streams["private-A"].received]
    group = [result(e) for e in streams["group-B"].received]
    assert [r["task_id"] for r in private] == [replies[0], replies[2]]
    assert [r["task_id"] for r in group] == [replies[1]]
    returned = [r["text"].partition(":") for r in (private[0], group[0], private[1])]
    assert [r[2] for r in returned] == [f" {word}\ncontinued" for word in ("one", "two", "three")]
    assert len({r[0] for r in returned}) == 3
    await agent.run_turn()
    assert sum(len(s.received) for s in streams.values()) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("input_text", ["empty", "cancelled", "rpc_error"])
async def test_no_text_relay_when_empty_or_unsuccessful(run_setup, input_text):
    agent, streams = run_setup()
    task = await agent.enqueue(input_text, [], reply_to="private-A")
    with pytest.raises(AgentTurnError) as error:
        await agent.run_turn()
    assert error.value.reply_targets == {"private-A": [task]}
    assert agent.connection is None and agent.pending is None
    assert not any(s.received for s in streams.values())


@pytest.mark.asyncio
async def test_local_cancel_does_not_deliver_partial_output(run_setup):
    agent, streams = run_setup()
    await agent.enqueue("hold", [], reply_to="private-A")
    saw_chunk = asyncio.Event()
    append = agent.history.append

    async def append_with_event(record, *args, **kwargs):
        await append(record, *args, **kwargs)
        if "unfinished" in json.dumps(record):
            saw_chunk.set()

    agent.history.append = append_with_event
    task = asyncio.create_task(agent.run_turn())
    try:
        await asyncio.wait_for(saw_chunk.wait(), 8)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert agent.backend_state["stop_reason"] == "cancelled"
    assert agent.connection is None and agent.pending is None
    assert not any(s.received for s in streams.values())


@pytest.mark.asyncio
async def test_webui_input_without_reply_target_stays_in_rollout(run_setup):
    agent, streams = run_setup()
    await agent.enqueue("webui only", [])
    await agent.run_turn()
    assert not any(s.received for s in streams.values())
    assert "webui only" in (agent.history.root / "rollout.jsonl").read_text()


@pytest.mark.asyncio
@pytest.mark.parametrize("focus", [True, False])
async def test_unsafe_planner_recipients_are_rejected(run_setup, focus):
    agent, streams = run_setup()
    if focus:
        streams["private-A"]._focus_group = object()
    else:
        agent.service.config.planner_enabled = True
        agent.service.config.planner_sessions = ["private-A"]
    await agent.enqueue("sensitive", [], reply_to="private-A")
    with pytest.raises(AgentTurnError, match="无法投递到原聊天"):
        await agent.run_turn()
    assert not any(s.received for s in streams.values())


@pytest.mark.asyncio
async def test_agent_tool_mode_still_mounts_mcp_without_auto_delivery(run_setup):
    agent, streams = run_setup(manual=True)
    assert AgentConfig().reply_delivery == "agent_tool"
    await agent.enqueue("legacy text", [], reply_to="private-A")
    try:
        await agent.run_turn()
        assert agent.mcp is not None and agent.external_session_id
        assert not any(s.received for s in streams.values())
    finally:
        await agent.close()
