"""seren §33：reference_info（宿主事实/记忆参考）必须进入 replyer 请求消息。

隔离模式（enable_planner_reasoning_to_replyer=false）下，reply.py 把事实性工具
结果经 reference_info 传入 replyer；提示词组装层不得将其丢弃。回归背景见 SEREN.md §33。
"""
from types import SimpleNamespace

from src.chat.replyer.maisaka_generator_base import BaseMaisakaReplyGenerator


class _StubLLMClient:
    def __init__(self, **_kwargs) -> None:
        pass


def _make_generator(monkeypatch):
    gen = BaseMaisakaReplyGenerator(
        llm_client_cls=_StubLLMClient,
        load_prompt_func=lambda *args, **kwargs: "测试系统提示",
        enable_visual_message=False,
        replyer_mode="text",
    )
    monkeypatch.setattr(
        "src.chat.replyer.maisaka_generator_base.global_config",
        SimpleNamespace(
            bot=SimpleNamespace(nickname="BOT", alias_names=[]),
            personality=SimpleNamespace(personality="", reply_style="", multiple_reply_style=[]),
            experimental=SimpleNamespace(emotion_trait="", replyer_retro_prompt=False),
            visual=SimpleNamespace(max_image_num=0),
        ),
    )
    monkeypatch.setattr(gen, "_build_group_chat_attention_block", lambda _session_id: "")
    monkeypatch.setattr(gen, "_build_history_messages", lambda *args, **kwargs: [])
    return gen


def test_reference_info_reaches_replyer_request_messages(monkeypatch):
    """隔离模式下宿主事实/记忆参考不得在提示词组装时被丢弃。"""
    gen = _make_generator(monkeypatch)

    messages = gen._build_request_messages(
        chat_history=[],
        reply_message=None,
        reply_reason="",
        reference_info="FACT_SENTINEL_已验证的搜索结果",
        reply_tool_args={},
    )

    joined = "".join(repr(message) for message in messages)
    assert "FACT_SENTINEL_已验证的搜索结果" in joined


def test_reply_reference_still_honored_for_non_isolated_path(monkeypatch):
    """非隔离路径（显式 reply_reference）原有行为不受本次修复影响。"""
    gen = _make_generator(monkeypatch)

    messages = gen._build_request_messages(
        chat_history=[],
        reply_message=None,
        reply_reason="",
        reference_info="",
        reply_tool_args={"reply_reference": "PLANNER_REF_显式参考"},
    )

    joined = "".join(repr(message) for message in messages)
    assert "PLANNER_REF_显式参考" in joined
