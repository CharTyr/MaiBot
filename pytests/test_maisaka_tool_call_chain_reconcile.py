from datetime import datetime
from types import SimpleNamespace

from src.core.tooling import ToolExecutionResult
from src.llm_models.model_client import gemini_client
from src.llm_models.payload_content.message import MessageBuilder, RoleType
from src.llm_models.payload_content.tool_option import ToolCall
from src.maisaka.context.history import reconcile_incomplete_tool_call_chains
from src.maisaka.context.messages import AssistantMessage, ToolResultMessage
from src.maisaka.reasoning_engine import MaisakaReasoningEngine


def _assistant_message(content: str, tool_calls: list[ToolCall]) -> AssistantMessage:
    return AssistantMessage(
        content=content,
        timestamp=datetime.now(),
        tool_calls=tool_calls,
    )


def _tool_result(tool_call_id: str, tool_name: str, content: str = "ok") -> ToolResultMessage:
    return ToolResultMessage(
        content=content,
        timestamp=datetime.now(),
        tool_call_id=tool_call_id,
        tool_name=tool_name,
    )


def test_reconcile_incomplete_tool_call_chains_keeps_only_calls_with_results() -> None:
    reply_call = ToolCall(call_id="reply-call", func_name="reply", args={})
    wait_call = ToolCall(call_id="wait-call", func_name="wait", args={"seconds": 3})
    chat_history = [
        _assistant_message("mixed tools", [wait_call, reply_call]),
        _tool_result("reply-call", "reply"),
    ]

    reconciled_history, changed_count = reconcile_incomplete_tool_call_chains(chat_history)

    assert changed_count == 1
    assistant_message = reconciled_history[0]
    assert isinstance(assistant_message, AssistantMessage)
    assert [tool_call.call_id for tool_call in assistant_message.tool_calls] == ["reply-call"]
    assert len(reconciled_history) == 2


def test_reconcile_incomplete_tool_call_chains_drops_empty_assistant_without_content() -> None:
    wait_call = ToolCall(call_id="wait-call", func_name="wait", args={"seconds": 3})
    chat_history = [_assistant_message("", [wait_call])]

    reconciled_history, changed_count = reconcile_incomplete_tool_call_chains(chat_history)

    assert changed_count == 2
    assert reconciled_history == []


def test_reconcile_incomplete_tool_call_chains_keeps_assistant_text_without_tool_calls() -> None:
    wait_call = ToolCall(call_id="wait-call", func_name="wait", args={"seconds": 3})
    chat_history = [_assistant_message("only wait was requested", [wait_call])]

    reconciled_history, changed_count = reconcile_incomplete_tool_call_chains(chat_history)

    assert changed_count == 1
    assistant_message = reconciled_history[0]
    assert isinstance(assistant_message, AssistantMessage)
    assert assistant_message.content == "only wait was requested"
    assert assistant_message.tool_calls == []


def test_gemini_convert_messages_merges_parallel_tool_responses_into_one_turn() -> None:
    tool_calls = [
        ToolCall(call_id="call-1", func_name="reply", args={"msg_id": "1"}),
        ToolCall(call_id="call-2", func_name="tool_search", args={"query": "weather"}),
    ]
    assistant_message = MessageBuilder().set_role(RoleType.Assistant).set_tool_calls(tool_calls).build()
    first_tool_message = (
        MessageBuilder()
        .set_role(RoleType.Tool)
        .set_tool_call_id("call-1")
        .set_tool_name("reply")
        .add_text_content('{"ok": true}')
        .build()
    )
    second_tool_message = (
        MessageBuilder()
        .set_role(RoleType.Tool)
        .set_tool_call_id("call-2")
        .set_tool_name("tool_search")
        .add_text_content('{"matched_tool_names": ["get_weather"]}')
        .build()
    )

    contents, _ = gemini_client._convert_messages(
        [assistant_message, first_tool_message, second_tool_message]
    )

    assert len(contents) == 2
    assert len(contents[0].parts) == 2
    assert len(contents[1].parts) == 2
    assert contents[1].role == "tool"
    assert contents[1].parts[0].function_response is not None
    assert contents[1].parts[0].function_response.id == "call-1"
    assert contents[1].parts[1].function_response is not None
    assert contents[1].parts[1].function_response.id == "call-2"


def test_wait_tool_result_removes_call_from_assistant_history() -> None:
    wait_call = ToolCall(call_id="wait-call", func_name="wait", args={"seconds": 3})
    runtime = SimpleNamespace(
        _chat_history=[
            AssistantMessage(
                content="先等待",
                timestamp=datetime.now(),
                tool_calls=[wait_call],
            )
        ]
    )
    engine = MaisakaReasoningEngine(runtime)  # type: ignore[arg-type]
    engine._append_tool_execution_result(
        wait_call,
        ToolExecutionResult(
            tool_name="wait",
            success=True,
            content="进入等待",
            metadata={"pause_execution": True},
        ),
    )

    assert runtime._chat_history[0].content == "先等待"
    assert runtime._chat_history[0].tool_calls == []


def test_trim_unexecuted_tool_calls_removes_pending_calls_only() -> None:
    wait_call = ToolCall(call_id="wait-call", func_name="wait", args={"seconds": 3})
    reply_call = ToolCall(call_id="reply-call", func_name="reply", args={})
    runtime = SimpleNamespace(
        _chat_history=[
            AssistantMessage(
                content="mixed batch",
                timestamp=datetime.now(),
                tool_calls=[wait_call, reply_call],
            )
        ]
    )
    engine = MaisakaReasoningEngine(runtime)  # type: ignore[arg-type]

    engine._trim_unexecuted_tool_calls_from_history([reply_call])

    assert [tool_call.call_id for tool_call in runtime._chat_history[0].tool_calls] == ["wait-call"]


def test_timing_gate_wait_execution_strips_call_without_tool_result() -> None:
    wait_call = ToolCall(call_id="wait-call", func_name="wait", args={"seconds": 3})
    runtime = SimpleNamespace(_chat_history=[])
    engine = MaisakaReasoningEngine(runtime)  # type: ignore[arg-type]

    engine._append_timing_gate_execution_result(
        response=SimpleNamespace(
            content="先等待再继续",
            raw_message=SimpleNamespace(timestamp=datetime.now()),
        ),
        tool_call=wait_call,
        result=ToolExecutionResult(
            tool_name="wait",
            success=True,
            content="进入等待",
            metadata={"pause_execution": True},
        ),
    )

    assert len(runtime._chat_history) == 1
    assert runtime._chat_history[0].content == "先等待再继续"
    assert runtime._chat_history[0].tool_calls == []


def test_timing_gate_wait_without_content_drops_empty_assistant() -> None:
    wait_call = ToolCall(call_id="wait-call", func_name="wait", args={"seconds": 3})
    runtime = SimpleNamespace(_chat_history=[])
    engine = MaisakaReasoningEngine(runtime)  # type: ignore[arg-type]

    engine._append_timing_gate_execution_result(
        response=SimpleNamespace(
            content="",
            raw_message=SimpleNamespace(timestamp=datetime.now()),
        ),
        tool_call=wait_call,
        result=ToolExecutionResult(
            tool_name="wait",
            success=True,
            content="进入等待",
            metadata={"pause_execution": True},
        ),
    )

    assert runtime._chat_history == []


def test_tool_execution_context_keeps_anchor_message_for_host_identity() -> None:
    chat_stream = SimpleNamespace(
        is_group_session=True,
        group_id="real-group",
        user_id="",
        platform="qq",
    )
    runtime = SimpleNamespace(session_id="real-stream", chat_stream=chat_stream)
    anchor_message = SimpleNamespace()
    engine = MaisakaReasoningEngine(runtime)  # type: ignore[arg-type]

    context = engine._build_tool_execution_context(  # type: ignore[arg-type]
        "需要检索旧对话",
        anchor_message,
    )

    assert context.user_id == ""
    assert context.metadata["anchor_message"] is anchor_message
