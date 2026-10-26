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
        self.chat_stream = SimpleNamespace(platform="qq", is_group_session=True, group_id=None, user_id=None)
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
            debug=SimpleNamespace(replyer_retro_prompt=False),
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


@pytest.mark.asyncio
async def test_upstream_mode_never_pushes_memory_reference_to_replyer(monkeypatch):
    """上游模式：记忆由 planner 经 reply_reference 带入，宿主不得再直接注入 replyer。"""
    captured_replyer = _CapturedReplyer()
    tool_ctx = _ToolContext()
    merge_calls: list[str] = []

    monkeypatch.setattr(
        reply_module.config_module,
        "global_config",
        SimpleNamespace(
            experimental=SimpleNamespace(enable_rich_reply=False),
            debug=SimpleNamespace(replyer_retro_prompt=False),
            chat=SimpleNamespace(
                enable_planner_reasoning_to_replyer=True,
                reply_style=SimpleNamespace(enable_reply_quote=True),
            ),
        ),
    )
    monkeypatch.setattr(reply_module.replyer_manager, "get_replyer", lambda **_kwargs: captured_replyer)
    monkeypatch.setattr(reply_module, "_extract_factual_tool_results", lambda _history: "工具返回：上游模式不该出现")
    monkeypatch.setattr(
        reply_module,
        "merge_heuristic_memory_reference_for_replyer",
        lambda *, session_id, reference_info: merge_calls.append(session_id) or "【启发式记忆-内部参考】不该直接塞给 replyer",
    )
    monkeypatch.setattr(reply_module, "_use_expression_intent", lambda: True)

    await reply_module.handle_tool(
        tool_ctx,
        ToolInvocation(
            tool_name="reply",
            arguments={
                "msg_id": "target-1",
                "reply_reference": "当前话题：给爷爷买老头乐代步",
                "voice_reply": True,
            },
            reasoning="Planner 的完整思维链",
        ),
    )

    assert merge_calls == []
    assert captured_replyer.kwargs["reference_info"] == ""
    assert captured_replyer.kwargs["reply_tool_args"]["reply_reference"] == "当前话题：给爷爷买老头乐代步"
    # 上游行为（2026-10 sync 合入）：reply_reference 非空时 reply_reason 置空，
    # 避免 planner 自由文本与 reference 重复进入 replyer。
    assert captured_replyer.kwargs["reply_reason"] == ""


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
        reply_message=target,
        chat_history=history,
    )

    assert "本次回复目标：\n我今晚又睡不着了" in query
    assert "最近真实聊天：\n-  user: 刚刚还在聊睡眠质量和翻来覆去" in query
    assert "Planner" not in query


# --- §30 事实通道：反向扫描必须能跨过模型输出 ---

from datetime import datetime

from src.common.data_models.message_component_data_model import MessageSequence, TextComponent
from src.llm_models.payload_content.context_item import (
    AssistantMessageItem,
    ContextItemMeta,
    ContextTextPart,
)
from src.maisaka.context.messages import (
    ModelOutputContextMessage,
    SessionBackedMessage,
    ToolResultMessage,
)


def _tool_result(content: str, tool_name: str = "web_search") -> ToolResultMessage:
    return ToolResultMessage(
        content=content,
        timestamp=datetime.now(),
        tool_call_id="call-1",
        logical_turn_id="turn-1",
        tool_name=tool_name,
        success=True,
    )


def _model_output(text: str) -> ModelOutputContextMessage:
    return ModelOutputContextMessage(
        output_item=AssistantMessageItem(
            meta=ContextItemMeta.create(item_id="assistant-1", logical_turn_id="turn-1"),
            parts=(ContextTextPart(text),),
        )
    )


def _user_message(text: str) -> SessionBackedMessage:
    raw_message = MessageSequence([TextComponent(text)])
    return SessionBackedMessage(
        raw_message=raw_message,
        visible_text=text,
        timestamp=datetime.now(),
        message_id=f"user-{abs(hash(text)) % 100000}",
        original_message=SimpleNamespace(raw_message=raw_message, received_at=None),
    )


def test_factual_scan_crosses_model_output_and_collects_this_turn_results() -> None:
    """模型输出不能终止反向扫描：本轮工具事实必须被收集。"""
    history = [
        _user_message("SANABI 是哪个国家做的"),
        _tool_result("搜索结果：SANABI 由韩国 Wonder Potion 开发"),
        _model_output("查到资料了，准备回复"),
    ]
    assert "Wonder Potion" in reply_module._extract_factual_tool_results(history)


def test_factual_scan_stops_at_previous_user_message() -> None:
    """上一轮的旧工具结果不得混进本轮。"""
    history = [
        _tool_result("上一轮的旧结果"),
        _user_message("换个话题"),
        _tool_result("本轮的新结果"),
    ]
    collected = reply_module._extract_factual_tool_results(history)
    assert "本轮的新结果" in collected
    assert "旧结果" not in collected


def test_factual_scan_ignores_non_whitelisted_tools() -> None:
    """白名单之外的工具结果不得进入事实通道。"""
    history = [
        _tool_result("图片分析结果", tool_name="search_image"),
        _model_output("看过了"),
    ]
    assert reply_module._extract_factual_tool_results(history) == ""
