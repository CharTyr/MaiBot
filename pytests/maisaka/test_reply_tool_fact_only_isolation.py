from types import SimpleNamespace

import pytest

from src.chat.replyer.maisaka_expression_selector import MaisakaExpressionSelector
from src.core.tooling import ToolInvocation
from src.maisaka.builtin_tool import reply as reply_module


class _CapturedReplyer:
    def __init__(self) -> None:
        self.kwargs = None

    async def generate_reply_with_context(self, **kwargs):
        self.kwargs = kwargs
        raise RuntimeError("stop after capturing replyer boundary")


class _Runtime:
    def __init__(self) -> None:
        self._chat_history = []
        self.session_id = "test-session"
        self.chat_stream = object()
        self.log_prefix = "[test]"

    def find_source_message_by_id(self, message_id: str):
        assert message_id == "target-1"
        return object()

    def _update_stage_status(self, *_args) -> None:
        pass


class _ToolContext:
    def __init__(self) -> None:
        self.runtime = _Runtime()

    def build_failure_result(self, *_args, **kwargs):
        return kwargs


@pytest.mark.asyncio
async def test_isolated_reply_passes_only_host_extracted_tool_facts_to_replyer(monkeypatch):
    """Planner-authored reply_reference must not bypass factual-result isolation."""
    captured_replyer = _CapturedReplyer()
    tool_ctx = _ToolContext()

    monkeypatch.setattr(
        reply_module.config_module,
        "global_config",
        SimpleNamespace(
            experimental=SimpleNamespace(enable_rich_reply=False),
            chat=SimpleNamespace(
                enable_planner_reasoning_to_replyer=False,
                reply_style=SimpleNamespace(enable_reply_quote=True),
            ),
        ),
    )
    monkeypatch.setattr(reply_module.replyer_manager, "get_replyer", lambda **_kwargs: captured_replyer)
    monkeypatch.setattr(reply_module, "_extract_factual_tool_results", lambda _history: "工具返回：已验证的客观事实")
    monkeypatch.setattr(
        reply_module,
        "merge_heuristic_memory_reference_for_replyer",
        lambda *, session_id, reference_info: reference_info,
    )
    monkeypatch.setattr(reply_module, "_use_expression_intent", lambda: True)

    await reply_module.handle_tool(
        tool_ctx,
        ToolInvocation(
            tool_name="reply",
            arguments={
                "msg_id": "target-1",
                "reply_reference": "Planner 策略：顺着旧睡眠梗再嘲一下",
                "reply_style": "长回复",
                "expression_intent": {"reply_act": "继续展开旧话题", "tone": "说教"},
                "voice_reply": True,
            },
            reasoning="Planner 的完整思维链也不能传过去",
        ),
    )

    assert captured_replyer.kwargs["reply_reason"] == ""
    assert captured_replyer.kwargs["reference_info"] == "工具返回：已验证的客观事实"
    assert captured_replyer.kwargs["reply_tool_args"] == {"voice_reply": True}


def test_expression_query_uses_real_chat_when_planner_guidance_is_absent():
    target = SimpleNamespace(
        processed_plain_text="我今晚又睡不着了",
        timestamp=None,
        role="user",
    )
    history = [
        SimpleNamespace(
            processed_plain_text="刚刚还在聊睡眠质量和翻来覆去",
            timestamp=None,
            role="user",
        )
    ]

    query = MaisakaExpressionSelector._build_expression_query_text(
        reply_reason="",
        reply_tool_args={},
        use_expression_intent=True,
        reply_message=target,
        chat_history=history,
    )

    assert "本次回复目标：\n我今晚又睡不着了" in query
    assert "最近真实聊天：\n-  user: 刚刚还在聊睡眠质量和翻来覆去" in query
    assert "Planner" not in query
