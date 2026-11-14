from types import SimpleNamespace

import pytest

from src.core.tooling import ToolExecutionContext, ToolInvocation
from src.plugin_runtime.component_query import ComponentQueryService
from src.plugin_runtime.host.component_registry import ToolEntry


def _build_tool_entry() -> ToolEntry:
    return ToolEntry(
        name="search_chat_history",
        component_type="TOOL",
        plugin_id="char-tyr.mai-history-search",
        metadata={
            "description": "检索历史聊天记录",
            "parameters_raw": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                },
            },
        },
    )


def test_tool_schema_rejects_additional_properties_without_mutating_entry() -> None:
    entry = _build_tool_entry()

    schema = ComponentQueryService._build_tool_parameters_schema(entry)

    assert schema is not None
    assert schema["additionalProperties"] is False
    assert "additionalProperties" not in entry.parameters_raw


def test_tool_payload_rejects_undeclared_identity_arguments() -> None:
    entry = _build_tool_entry()
    invocation = ToolInvocation(
        tool_name=entry.name,
        arguments={"query": "以前的链接", "user_id": "forged-admin"},
    )
    context = ToolExecutionContext(
        stream_id="real-stream",
        user_id="real-user",
        platform="qq",
    )

    with pytest.raises(ValueError, match="插件工具包含未声明参数: user_id"):
        ComponentQueryService._build_tool_invocation_payload(invocation, context, entry=entry)


def test_tool_payload_uses_host_context_for_undeclared_context_fields() -> None:
    entry = _build_tool_entry()
    invocation = ToolInvocation(
        tool_name=entry.name,
        arguments={"query": "以前的链接"},
    )
    context = ToolExecutionContext(
        stream_id="real-stream",
        group_id="real-group",
        user_id="real-user",
        platform="qq",
    )

    payload = ComponentQueryService._build_tool_invocation_payload(invocation, context, entry=entry)

    assert payload == {
        "query": "以前的链接",
        "stream_id": "real-stream",
        "chat_id": "real-stream",
        "group_id": "real-group",
        "user_id": "real-user",
        "platform": "qq",
    }


def test_tool_payload_uses_anchor_message_identity_for_group_chat() -> None:
    entry = _build_tool_entry()
    invocation = ToolInvocation(
        tool_name=entry.name,
        arguments={"query": "以前的链接"},
    )
    anchor_message = SimpleNamespace(
        message_info=SimpleNamespace(
            group_info=SimpleNamespace(group_id="real-group"),
            user_info=SimpleNamespace(user_id="real-user"),
        )
    )
    context = ToolExecutionContext(
        stream_id="real-stream",
        group_id="real-group",
        user_id="",
        platform="qq",
        metadata={"anchor_message": anchor_message},
    )

    payload = ComponentQueryService._build_tool_invocation_payload(invocation, context, entry=entry)

    assert payload["user_id"] == "real-user"
    assert payload["group_id"] == "real-group"
