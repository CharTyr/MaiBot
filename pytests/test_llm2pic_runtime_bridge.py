from pathlib import Path
from typing import Any
import json
from types import SimpleNamespace

import pytest

from src.plugin_runtime.runner.plugin_loader import PluginLoader


def _load_llm2pic_meta() -> Any:
    """通过运行时加载器导入 LLM2PIC 插件元数据。"""

    plugin_dir = Path("plugins/CharTyr_MaiBot_LLM2pic")
    loader = PluginLoader(host_version="1.0.0")
    discovered = loader._discover_single_candidate(plugin_dir)
    assert discovered is not None
    plugin_id, candidate = discovered
    meta = loader.load_candidate(plugin_id, candidate)
    assert meta is not None
    return meta


def _load_llm2pic_plugin() -> Any:
    """通过运行时加载器导入 LLM2PIC 插件实例。"""

    return _load_llm2pic_meta().instance


def test_llm2pic_registers_generation_entries_as_current_tools() -> None:
    """LLM2PIC 生图入口应直接注册为当前 Tool，而不是旧 Action 兼容组件。"""

    meta = _load_llm2pic_meta()
    components = {component["name"]: component for component in meta.instance.get_components()}

    for tool_name in ("draw_picture", "edit_picture"):
        component = components[tool_name]
        metadata = component["metadata"]
        assert component["type"] == "TOOL"
        assert metadata["invoke_method"] == "plugin.invoke_tool"
        assert metadata.get("legacy_component_type", "") == ""
        assert metadata["parameters"]
    draw_parameters = {parameter["name"]: parameter for parameter in components["draw_picture"]["metadata"]["parameters"]}
    assert draw_parameters["description"]["required"] is True
    assert "禁止把普通角色请求改成东雪莲" in draw_parameters["description"]["description"]
    assert "只是 @你/提到你/问你问题时禁止调用" in draw_parameters["description"]["description"]


def test_llm2pic_exposes_webui_grouped_endpoint_config_schema() -> None:
    """LLM2PIC 应向 WebUI 暴露按端点分组的配置 Schema。"""

    plugin = _load_llm2pic_plugin()
    default_config = plugin.get_default_config()
    schema = plugin.get_webui_config_schema(plugin_id="chartyr.maibot-llm2pic")

    assert default_config["plugin"]["config_version"] == "4.2.0"
    assert default_config["anime"]["newapi_nai"]["model_name"] == "nai-diffusion-4-5-full"
    assert schema["plugin_id"] == "chartyr.maibot-llm2pic"
    assert schema["sections"]["anime"]["fields"]["api_type"]["choices"] == [
        "regex_url",
        "newapi_nai",
        "openai",
        "gradio",
        "sd_api",
        "novelai",
    ]
    assert "newapi_nai" not in schema["sections"]["anime"]["fields"]
    assert schema["sections"]["anime_newapi_nai"]["name"] == "anime.newapi_nai"
    assert schema["sections"]["anime_newapi_nai"]["fields"]["base_url"]["type"] == "string"
    assert schema["sections"]["anime_newapi_nai"]["fields"]["api_key"]["ui_type"] == "password"
    assert schema["sections"]["anime_newapi_nai"]["fields"]["extra_params"]["ui_type"] == "textarea"
    assert "openai" not in schema["sections"]["edit"]["fields"]
    assert schema["sections"]["edit_openai"]["name"] == "edit.openai"
    assert schema["sections"]["edit_openai"]["fields"]["base_url"]["type"] == "string"


def test_llm2pic_normalizes_legacy_flat_endpoint_config() -> None:
    """WebUI/运行时归一化应兼容旧平铺字段并迁移到当前 api_type 分组。"""

    plugin = _load_llm2pic_plugin()
    normalized, changed = plugin.normalize_plugin_config(
        {
            "plugin": {"enabled": True, "config_version": "4.1.0"},
            "generation": {},
            "anime": {
                "enabled": True,
                "api_type": "newapi_nai",
                "base_url": "https://api.tuercha.com/v1",
                "api_key": "newapi-key",
                "model_name": "nai-diffusion-4-5-full",
                "custom_prompt_add": "artist tags",
                "newapi_nai_negative_prompt": "bad anatomy",
                "newapi_nai_steps": 23,
            },
            "edit": {"enabled": False, "api_type": "openai"},
            "llm": {},
            "components": {},
        }
    )

    assert changed is True
    assert "base_url" not in normalized["anime"]
    assert normalized["anime"]["newapi_nai"]["base_url"] == "https://api.tuercha.com/v1"
    assert normalized["anime"]["newapi_nai"]["api_key"] == "newapi-key"
    assert normalized["anime"]["newapi_nai"]["negative_prompt"] == "bad anatomy"
    assert normalized["anime"]["newapi_nai"]["steps"] == 23


def test_llm2pic_normalizes_config_missing_plugin_version() -> None:
    """已有 [plugin] 但缺少 config_version 时应自动补齐，避免运行时跳过激活。"""

    plugin = _load_llm2pic_plugin()
    normalized, changed = plugin.normalize_plugin_config(
        {
            "plugin": {"enabled": True},
            "anime": {"enabled": True, "api_type": "regex_url"},
        }
    )

    assert changed is True
    assert normalized["plugin"]["enabled"] is True
    assert normalized["plugin"]["config_version"] == "4.2.0"


@pytest.mark.asyncio
async def test_llm2pic_direct_model_name_uses_planner_task_with_model_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LLM2PIC 配置具体模型名时应直连该模型，任务组仅作为回退。"""

    plugin = _load_llm2pic_plugin()

    from src.services import llm_service
    from src.llm_models import utils_model

    monkeypatch.setattr(llm_service, "get_available_models", lambda: {"planner": object()})
    monkeypatch.setattr(utils_model.TempMethodsLLMUtils, "get_model_info_by_name", lambda _model_name: object())
    plugin.set_plugin_config({"llm": {"model_name": "char-grok-4.20-0309-non-reasoning"}})

    target = await plugin._ctx_resolve_llm_target()

    assert target.task_name == "planner"
    assert target.model_name == "char-grok-4.20-0309-non-reasoning"


@pytest.mark.asyncio
async def test_llm2pic_falls_back_to_planner_for_removed_legacy_model_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LLM2PIC 旧配置指向已不在任务列表里的模型时，不应把无效名称传给 ctx.llm。"""

    plugin = _load_llm2pic_plugin()

    from src.services import llm_service

    monkeypatch.setattr(llm_service, "get_available_models", lambda: {"planner": object()})
    plugin.set_plugin_config({"llm": {"model_name": "removed-concrete-model"}})

    assert await plugin._ctx_get_llm_model_name() == "planner"


@pytest.mark.asyncio
async def test_llm2pic_danbooru_falls_back_to_planner_when_direct_model_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """指定具体模型失败时，应再用 planner 任务组生成提示词。"""

    plugin = _load_llm2pic_plugin()

    from src.services import llm_service
    from src.llm_models import utils_model

    calls: list[dict[str, Any]] = []

    monkeypatch.setattr(llm_service, "get_available_models", lambda: {"planner": object()})
    monkeypatch.setattr(utils_model.TempMethodsLLMUtils, "get_model_info_by_name", lambda _model_name: object())

    async def fake_direct_generate(**kwargs: Any) -> dict[str, Any]:
        calls.append({"kind": "direct", **kwargs})
        return {"success": False, "error": "direct model failed", "response": ""}

    class _FakeLLM:
        async def generate(self, **kwargs: Any) -> dict[str, Any]:
            calls.append({"kind": "fallback", **kwargs})
            return {
                "success": True,
                "response": '{"version":3,"format":"single","intent":"normal","continuity":"new","global":["solo","1girl","cat ears"],"people":[]}',
            }

    monkeypatch.setattr(plugin, "_ctx_generate_with_direct_model", fake_direct_generate)
    plugin._set_context(SimpleNamespace(llm=_FakeLLM()))
    plugin.set_plugin_config(
        {
            "llm": {"model_name": "char-grok-4.20-0309-non-reasoning", "prompt_mode": "danbooru"},
            "tag_retriever": {"enabled": False},
        }
    )

    result = await plugin._ctx_generate_prompt_with_style(
        user_request="画猫耳少女",
        chat_messages="",
        persona="",
        selfie_mode=False,
        nsfw_allowed=False,
        custom_system_prompt="",
    )

    assert result.success is True
    assert result.prompt == "solo, 1girl, cat ears"
    assert calls[0]["kind"] == "direct"
    assert calls[0]["task_name"] == "planner"
    assert calls[0]["model_name"] == "char-grok-4.20-0309-non-reasoning"
    assert calls[1]["kind"] == "fallback"
    assert calls[1]["model"] == "planner"


@pytest.mark.asyncio
async def test_llm2pic_prompt_keeps_user_request_above_chat_context() -> None:
    """提示词生成应明确要求用户绘图请求优先于聊天上下文。"""

    plugin = _load_llm2pic_plugin()
    captured: dict[str, Any] = {}

    class _FakeLLM:
        async def generate(self, **kwargs: Any) -> dict[str, Any]:
            captured.update(kwargs)
            return {
                "success": True,
                "response": '{"version":3,"format":"single","intent":"normal","continuity":"new","global":["solo","1girl","alice"],"people":[]}',
            }

    plugin._set_context(SimpleNamespace(llm=_FakeLLM()))
    plugin.set_plugin_config({"llm": {"model_name": "", "prompt_mode": "danbooru"}, "tag_retriever": {"enabled": False}})

    result = await plugin._ctx_generate_prompt_with_style(
        user_request="天丼爱丽丝",
        chat_messages="未知用户: 真有人给鸡煲做爱丽丝皮啊\n未知用户: @東雪蓮 画一张天丼爱丽丝",
        persona="你的名字是东雪莲。",
        selfie_mode=False,
        nsfw_allowed=False,
        custom_system_prompt="系统提示 {persona}",
    )

    assert result.success is True
    assert result.prompt == "solo, 1girl, alice"
    assert result.style == "anime"
    assert result.characters is None
    sent_prompt = captured["prompt"]
    assert "Danbooru" in sent_prompt
    assert "用户绘图请求永远高于聊天上下文和人设" in sent_prompt
    assert "天丼爱丽丝" in sent_prompt


@pytest.mark.asyncio
async def test_llm2pic_danbooru_nsfw_allowed_uses_nsfw_template() -> None:
    """planner 传 nsfw_allowed=true 时应使用 NSFW Danbooru 模板。"""

    plugin = _load_llm2pic_plugin()
    captured: dict[str, Any] = {}

    class _FakeLLM:
        async def generate(self, **kwargs: Any) -> dict[str, Any]:
            captured.update(kwargs)
            return {
                "success": True,
                "response": '{"version":3,"format":"single","intent":"normal","continuity":"new","global":["nsfw","solo","1girl"],"people":[]}',
            }

    plugin._set_context(SimpleNamespace(llm=_FakeLLM()))
    plugin.set_plugin_config(
        {
            "llm": {"model_name": "", "prompt_mode": "danbooru", "danbooru_sfw_mode": True},
            "tag_retriever": {"enabled": False},
        }
    )

    result = await plugin._ctx_generate_prompt_with_style(
        user_request="成人向画一张女孩",
        chat_messages="",
        persona="",
        selfie_mode=False,
        nsfw_allowed=True,
        custom_system_prompt="",
    )

    assert result.success is True
    assert result.prompt == "nsfw, solo, 1girl"
    assert result.style == "anime"
    assert result.characters is None
    assert "NSFW 处理能力" in captured["prompt"]
    assert "SFW 模式限制" not in captured["prompt"]


@pytest.mark.asyncio
async def test_llm2pic_direct_pic_converts_natural_language_to_danbooru(monkeypatch: pytest.MonkeyPatch) -> None:
    """/pic 文生图应先把自然语言转写为 Danbooru tags。"""

    plugin = _load_llm2pic_plugin()
    calls: dict[str, Any] = {}

    class _FakeLLM:
        async def generate(self, **kwargs: Any) -> dict[str, Any]:
            calls["llm_prompt"] = kwargs["prompt"]
            return {
                "success": True,
                "response": '{"version":3,"format":"single","intent":"normal","continuity":"new","global":["solo","1girl","cat ears"],"people":[]}',
            }

    async def _fake_run_draw_pipeline(ctx: Any) -> bool:
        # /pic 已迁到 pipeline；拦截出图，只验证 prompt 生成与上下文透传
        result = await ctx.proxy._generate_prompt_with_style(
            user_request=ctx.user_request or "根据聊天内容生成一张合适的图片",
            chat_messages=ctx.chat_messages,
            persona=ctx.persona,
            selfie_mode=ctx.selfie_mode,
            nsfw_allowed=ctx.nsfw_allowed,
            custom_system_prompt=ctx.custom_system_prompt,
        )
        calls["prompt_result"] = result
        calls["ctx"] = ctx
        return True

    # PluginLoader 以 _maibot_plugin_<id> 加载，必须 patch 实例所在模块
    import sys

    plugin_module = sys.modules[plugin.__class__.__module__]
    monkeypatch.setattr(plugin_module, "run_draw_pipeline", _fake_run_draw_pipeline)
    monkeypatch.setattr(plugin, "_try_acquire_generation_lock", lambda *_args, **_kwargs: True)
    plugin._set_context(
        SimpleNamespace(
            llm=_FakeLLM(),
            character=SimpleNamespace(get_personality_info=lambda: ""),
        )
    )
    plugin.set_plugin_config(
        {
            "llm": {"model_name": "", "prompt_mode": "danbooru", "danbooru_sfw_mode": True},
            "tag_retriever": {"enabled": False},
        }
    )

    await plugin._background_direct_pic(
        plugin_config=plugin.get_plugin_config_data(),
        stream_id="test-stream",
        raw_prompt="画一只猫耳少女",
        manual_style="anime",
        nsfw_allowed=False,
    )

    assert "画一只猫耳少女" in calls["llm_prompt"]
    assert calls["prompt_result"].success is True
    assert calls["prompt_result"].prompt == "solo, 1girl, cat ears"
    assert calls["ctx"].manual_style == "anime"
    assert calls["ctx"].source == "direct_pic"


@pytest.mark.asyncio
async def test_llm2pic_direct_pic_nsfw_uses_nsfw_template(monkeypatch: pytest.MonkeyPatch) -> None:
    """/pic nsfw 应使用 NSFW Danbooru 模板。"""

    plugin = _load_llm2pic_plugin()
    calls: dict[str, Any] = {}

    class _FakeLLM:
        async def generate(self, **kwargs: Any) -> dict[str, Any]:
            calls["llm_prompt"] = kwargs["prompt"]
            return {
                "success": True,
                "response": '{"version":3,"format":"single","intent":"normal","continuity":"new","global":["nsfw","solo","1girl"],"people":[]}',
            }

    async def _fake_run_draw_pipeline(ctx: Any) -> bool:
        result = await ctx.proxy._generate_prompt_with_style(
            user_request=ctx.user_request or "根据聊天内容生成一张合适的图片",
            chat_messages=ctx.chat_messages,
            persona=ctx.persona,
            selfie_mode=ctx.selfie_mode,
            nsfw_allowed=ctx.nsfw_allowed,
            custom_system_prompt=ctx.custom_system_prompt,
        )
        calls["prompt_result"] = result
        calls["ctx"] = ctx
        return True

    # PluginLoader 以 _maibot_plugin_<id> 加载，必须 patch 实例所在模块
    import sys

    plugin_module = sys.modules[plugin.__class__.__module__]
    monkeypatch.setattr(plugin_module, "run_draw_pipeline", _fake_run_draw_pipeline)
    monkeypatch.setattr(plugin, "_try_acquire_generation_lock", lambda *_args, **_kwargs: True)
    plugin._set_context(
        SimpleNamespace(
            llm=_FakeLLM(),
            character=SimpleNamespace(get_personality_info=lambda: ""),
        )
    )
    plugin.set_plugin_config(
        {
            "llm": {"model_name": "", "prompt_mode": "danbooru", "danbooru_sfw_mode": True},
            "tag_retriever": {"enabled": False},
        }
    )

    await plugin._background_direct_pic(
        plugin_config=plugin.get_plugin_config_data(),
        stream_id="test-stream",
        raw_prompt="画一个成人向女孩",
        manual_style="anime",
        nsfw_allowed=True,
    )

    assert "NSFW 处理能力" in calls["llm_prompt"]
    assert "SFW 模式限制" not in calls["llm_prompt"]
    assert calls["prompt_result"].success is True
    assert calls["prompt_result"].prompt == "nsfw, solo, 1girl"
    assert calls["ctx"].nsfw_allowed is True


@pytest.mark.asyncio
async def test_llm2pic_legacy_prompt_mode_still_available() -> None:
    """legacy 模式应保留原 JSON 输出解析路径。"""

    plugin = _load_llm2pic_plugin()

    class _FakeLLM:
        async def generate(self, **kwargs: Any) -> dict[str, Any]:
            del kwargs
            return {"success": True, "response": '{"style":"anime","prompt":"legacy prompt"}'}

    plugin._set_context(SimpleNamespace(llm=_FakeLLM()))
    plugin.set_plugin_config({"llm": {"model_name": "", "prompt_mode": "legacy"}})

    result = await plugin._ctx_generate_prompt_with_style(
        user_request="画一张猫",
        chat_messages="",
        persona="",
        selfie_mode=False,
        nsfw_allowed=False,
        custom_system_prompt="",
    )

    assert result.success is True
    assert result.prompt == "legacy prompt"
    assert result.style == "anime"
    assert result.characters is None


def test_llm2pic_danbooru_structured_output_parser() -> None:
    """Danbooru JSON 输出应能渲染为最终 tag 串。"""

    from plugins.CharTyr_MaiBot_LLM2pic.core.utils.prompt_output_parser import parse_prompt_from_structured_output

    text = '{"version":3,"format":"single","global":["solo","1girl"],"people":[["smile","classroom"]]}'

    assert parse_prompt_from_structured_output(text) == "solo, 1girl, smile, classroom"


@pytest.mark.asyncio
async def test_llm2pic_danbooru_removes_unrequested_self_character() -> None:
    """非本人请求中误出的 AzumaSeren tag 应被确定性移除。"""

    plugin = _load_llm2pic_plugin()

    class _FakeLLM:
        async def generate(self, **kwargs: Any) -> dict[str, Any]:
            del kwargs
            return {
                "success": True,
                "response": json.dumps(
                    {
                        "version": 3,
                        "format": "single",
                        "intent": "normal",
                        "continuity": "new",
                        "global": [
                            "solo",
                            "1girl",
                            "{{{character:AzumaSeren}}}",
                            "white_hair",
                            "angry",
                            "year 2025",
                        ],
                        "people": [],
                    }
                ),
            }

    plugin._set_context(SimpleNamespace(llm=_FakeLLM()))
    plugin.set_plugin_config({"llm": {"model_name": "", "prompt_mode": "danbooru"}, "tag_retriever": {"enabled": False}})

    result = await plugin._ctx_generate_prompt_with_style(
        user_request="画一个生气的女孩",
        chat_messages="",
        persona="你的名字是东雪莲。",
        selfie_mode=False,
        nsfw_allowed=False,
        custom_system_prompt="",
    )

    assert result.success is True
    assert "AzumaSeren" not in result.prompt
    assert "character:AzumaSeren" not in result.prompt
    assert "white_hair" not in result.prompt


@pytest.mark.asyncio
async def test_llm2pic_danbooru_keeps_requested_chinese_shorthand_appearance() -> None:
    """用户用白毛/紫眼等口语指定外貌时不应误删对应 tag。"""

    plugin = _load_llm2pic_plugin()

    class _FakeLLM:
        async def generate(self, **kwargs: Any) -> dict[str, Any]:
            del kwargs
            return {
                "success": True,
                "response": json.dumps(
                    {
                        "version": 3,
                        "format": "single",
                        "intent": "normal",
                        "continuity": "new",
                        "global": ["solo", "1girl", "white hair", "purple eyes", "school uniform"],
                        "people": [],
                    }
                ),
            }

    plugin._set_context(SimpleNamespace(llm=_FakeLLM()))
    plugin.set_plugin_config({"llm": {"model_name": "", "prompt_mode": "danbooru"}, "tag_retriever": {"enabled": False}})

    result = await plugin._ctx_generate_prompt_with_style(
        user_request="画一个白毛紫眼的女孩",
        chat_messages="",
        persona="你的名字是东雪莲。",
        selfie_mode=False,
        nsfw_allowed=False,
        custom_system_prompt="",
    )

    assert result.success is True
    assert "white hair" in result.prompt
    assert "purple eyes" in result.prompt


@pytest.mark.asyncio
async def test_llm2pic_danbooru_keeps_requested_self_character() -> None:
    """明确要求东雪莲时应保留 AzumaSeren tag。"""

    plugin = _load_llm2pic_plugin()

    class _FakeLLM:
        async def generate(self, **kwargs: Any) -> dict[str, Any]:
            del kwargs
            return {
                "success": True,
                "response": json.dumps(
                    {
                        "version": 3,
                        "format": "single",
                        "intent": "normal",
                        "continuity": "new",
                        "global": ["solo", "1girl", "{{{character:AzumaSeren}}}", "white_robe", "year 2025"],
                        "people": [],
                    }
                ),
            }

    plugin._set_context(SimpleNamespace(llm=_FakeLLM()))
    plugin.set_plugin_config({"llm": {"model_name": "", "prompt_mode": "danbooru"}, "tag_retriever": {"enabled": False}})

    result = await plugin._ctx_generate_prompt_with_style(
        user_request="画东雪莲穿白袍",
        chat_messages="",
        persona="你的名字是东雪莲。",
        selfie_mode=False,
        nsfw_allowed=False,
        custom_system_prompt="",
    )

    assert result.success is True
    assert "character:AzumaSeren" in result.prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("user_request", ["画一个鸭子坐的莲莲", "画冬雪莲穿白袍"])
async def test_llm2pic_danbooru_keeps_requested_self_character_shorthand(user_request: str) -> None:
    """明确要求莲莲/冬雪莲时应按东雪莲本人处理，保留 AzumaSeren tag。"""

    plugin = _load_llm2pic_plugin()

    class _FakeLLM:
        async def generate(self, **kwargs: Any) -> dict[str, Any]:
            del kwargs
            return {
                "success": True,
                "response": json.dumps(
                    {
                        "version": 3,
                        "format": "single",
                        "intent": "normal",
                        "continuity": "new",
                        "global": ["solo", "1girl", "{{{character:AzumaSeren}}}", "duck sitting", "year 2025"],
                        "people": [],
                    }
                ),
            }

    plugin._set_context(SimpleNamespace(llm=_FakeLLM()))
    plugin.set_plugin_config({"llm": {"model_name": "", "prompt_mode": "danbooru"}, "tag_retriever": {"enabled": False}})

    result = await plugin._ctx_generate_prompt_with_style(
        user_request=user_request,
        chat_messages="",
        persona="你的名字是东雪莲。",
        selfie_mode=False,
        nsfw_allowed=False,
        custom_system_prompt="",
    )

    assert result.success is True
    assert "character:AzumaSeren" in result.prompt


def test_llm2pic_danbooru_multi_character_payload_parser() -> None:
    """Danbooru v3 multi JSON 应能提取 NewAPI characters[] payload。"""

    from plugins.CharTyr_MaiBot_LLM2pic.core.utils.prompt_output_parser import (
        extract_aspect_from_structured_output,
        parse_prompt_from_structured_output,
        resolve_multi_character_payload,
    )

    text = json.dumps(
        {
            "version": 3,
            "format": "multi",
            "aspect": "landscape",
            "global": ["2girls", "indoor", "year 2025"],
            "people": [["girl", "source#hugging"], ["girl", "target#hugged"]],
            "positions": ["B3", "D3"],
        }
    )
    rendered = parse_prompt_from_structured_output(text)

    assert rendered == "2girls, indoor, year 2025,\nchar1:girl, source#hugging,\nchar2:girl, target#hugged,"
    assert extract_aspect_from_structured_output(text) == "landscape"
    assert resolve_multi_character_payload(text, rendered or "") == {
        "global_text": "2girls, indoor, year 2025",
        "characters": [
            {"prompt": "girl, source#hugging", "negative_prompt": "", "position": "B3"},
            {"prompt": "girl, target#hugged", "negative_prompt": "", "position": "D3"},
        ],
        "has_coords": True,
    }


@pytest.mark.asyncio
async def test_llm2pic_danbooru_result_exposes_global_prompt_and_characters() -> None:
    """结构化多人结果应显式暴露 global_prompt 和 characters。"""

    plugin = _load_llm2pic_plugin()

    class _FakeLLM:
        async def generate(self, **kwargs: Any) -> dict[str, Any]:
            del kwargs
            return {
                "success": True,
                "response": json.dumps(
                    {
                        "version": 3,
                        "format": "multi",
                        "intent": "normal",
                        "continuity": "new",
                        "aspect": "landscape",
                        "global": ["2girls", "indoor", "year 2025"],
                        "people": [["girl", "source#hugging"], ["girl", "target#hugged"]],
                        "positions": ["B3", "D3"],
                    }
                ),
            }

    plugin._set_context(SimpleNamespace(llm=_FakeLLM()))
    plugin.set_plugin_config({"llm": {"model_name": "", "prompt_mode": "danbooru"}, "tag_retriever": {"enabled": False}})

    result = await plugin._ctx_generate_prompt_with_style(
        user_request="画两个女孩拥抱，左边主动抱右边",
        chat_messages="",
        persona="",
        selfie_mode=False,
        nsfw_allowed=False,
        custom_system_prompt="",
    )

    assert result.success is True
    assert result.prompt == "2girls, indoor, year 2025,\nchar1:girl, source#hugging,\nchar2:girl, target#hugged,"
    assert result.global_prompt == "2girls, indoor, year 2025"
    assert result.aspect == "landscape"
    assert result.characters == [
        {"prompt": "girl, source#hugging", "negative_prompt": "", "position": "B3"},
        {"prompt": "girl, target#hugged", "negative_prompt": "", "position": "D3"},
    ]


@pytest.mark.asyncio
async def test_llm2pic_danbooru_infers_aspect_when_missing() -> None:
    """LLM 未输出 aspect 时应按题材兜底推断画幅。"""

    plugin = _load_llm2pic_plugin()

    class _FakeLLM:
        async def generate(self, **kwargs: Any) -> dict[str, Any]:
            del kwargs
            return {
                "success": True,
                "response": json.dumps(
                    {
                        "version": 3,
                        "format": "single",
                        "intent": "normal",
                        "continuity": "new",
                        "global": ["scenery", "ocean", "sunset", "year 2025"],
                        "people": [],
                    }
                ),
            }

    plugin._set_context(SimpleNamespace(llm=_FakeLLM()))
    plugin.set_plugin_config({"llm": {"model_name": "", "prompt_mode": "danbooru"}, "tag_retriever": {"enabled": False}})

    result = await plugin._ctx_generate_prompt_with_style(
        user_request="画一张日落海边风景",
        chat_messages="",
        persona="",
        selfie_mode=False,
        nsfw_allowed=False,
        custom_system_prompt="",
    )

    assert result.success is True
    assert result.aspect == "landscape"


def test_llm2pic_newapi_nai_request_uses_inner_json_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    """NewAPI NAI 渠道应把真实绘图参数 JSON 字符串放入 messages[0].content。"""

    captured: dict[str, Any] = {}

    class _Response:
        status = 200

        def __enter__(self) -> "_Response":
            return self

        def __exit__(self, *args: Any) -> None:
            del args

        def read(self) -> bytes:
            return json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "content": "![image_0](data:image/png;base64,iVBORw0KGgo=)<!-- seeds:[123,null] -->"
                            }
                        }
                    ]
                }
            ).encode("utf-8")

    def fake_urlopen(req: Any, timeout: int = 0) -> _Response:
        captured["url"] = req.full_url
        captured["headers"] = dict(req.header_items())
        captured["timeout"] = timeout
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    from plugins.CharTyr_MaiBot_LLM2pic.image_clients import ImageClientMixin

    client = ImageClientMixin()

    success, result = client._make_newapi_nai_request(
        prompt="1girl, solo, detailed eyes",
        base_url="https://api.tuercha.com/v1",
        api_key="test-key",
        model="nai-diffusion-4-5-full",
        params={
            "negative_prompt": "lowres, bad anatomy",
            "size": "portrait",
            "steps": 23,
            "scale": 5,
            "sampler": "k_euler_ancestral",
            "image_format": "png",
            "max_tokens": 100000,
        },
    )

    assert success is True
    assert result == "iVBORw0KGgo="
    assert captured["url"] == "https://api.tuercha.com/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer test-key"
    assert captured["timeout"] == 180
    assert captured["body"]["model"] == "nai-diffusion-4-5-full"
    assert captured["body"]["stream"] is False
    assert captured["body"]["max_tokens"] == 100000

    inner_payload = json.loads(captured["body"]["messages"][0]["content"])
    assert inner_payload["model"] == "nai-diffusion-4-5-full"
    assert inner_payload["prompt"] == "1girl, solo, detailed eyes"
    assert inner_payload["size"] == [832, 1216]
    assert inner_payload["steps"] == 23
    assert inner_payload["scale"] == 5
    assert inner_payload["sampler"] == "k_euler_ancestral"
    assert inner_payload["n_samples"] == 1
    assert inner_payload["image_format"] == "png"
    assert inner_payload["negative_prompt"] == "lowres, bad anatomy"
    assert "characters" not in inner_payload


def test_llm2pic_newapi_nai_request_includes_supported_characters(monkeypatch: pytest.MonkeyPatch) -> None:
    """NAI4 NewAPI 请求应透传结构化多角色 payload。"""

    captured: dict[str, Any] = {}

    class _Response:
        status = 200

        def __enter__(self) -> "_Response":
            return self

        def __exit__(self, *args: Any) -> None:
            del args

        def read(self) -> bytes:
            return json.dumps(
                {"choices": [{"message": {"content": "data:image/png;base64,iVBORw0KGgo="}}]}
            ).encode("utf-8")

    def fake_urlopen(req: Any, timeout: int = 0) -> _Response:
        del timeout
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    from plugins.CharTyr_MaiBot_LLM2pic.image_clients import ImageClientMixin

    client = ImageClientMixin()
    success, _result = client._make_newapi_nai_request(
        prompt="2girls, indoor",
        base_url="https://api.tuercha.com/v1",
        api_key="test-key",
        model="nai-diffusion-4-5-full",
        params={"size": "portrait"},
        characters=[
            {"prompt": "girl, source#hugging", "negative_prompt": "", "position": "B3"},
            {"prompt": "girl, target#hugged", "negative_prompt": "", "position": "D3"},
        ],
    )

    assert success is True
    inner_payload = json.loads(captured["body"]["messages"][0]["content"])
    assert inner_payload["characters"] == [
        {"prompt": "girl, source#hugging", "position": "B3"},
        {"prompt": "girl, target#hugged", "position": "D3"},
    ]
    assert inner_payload["use_coords"] is True
    assert inner_payload["use_order"] is True


def test_llm2pic_newapi_nai_request_ignores_characters_for_non_nai4(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非 NAI4 模型应降级为单 prompt，不发送 characters[]。"""

    captured: dict[str, Any] = {}

    class _Response:
        status = 200

        def __enter__(self) -> "_Response":
            return self

        def __exit__(self, *args: Any) -> None:
            del args

        def read(self) -> bytes:
            return json.dumps(
                {"choices": [{"message": {"content": "data:image/png;base64,iVBORw0KGgo="}}]}
            ).encode("utf-8")

    def fake_urlopen(req: Any, timeout: int = 0) -> _Response:
        del timeout
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    from plugins.CharTyr_MaiBot_LLM2pic.image_clients import ImageClientMixin

    client = ImageClientMixin()
    client._make_newapi_nai_request(
        prompt="2girls, indoor",
        base_url="https://api.tuercha.com/v1",
        api_key="test-key",
        model="nai-diffusion-3",
        params={"size": "portrait"},
        characters=[
            {"prompt": "girl, source#hugging", "position": "B3"},
            {"prompt": "girl, target#hugged", "position": "D3"},
        ],
    )

    inner_payload = json.loads(captured["body"]["messages"][0]["content"])
    assert "characters" not in inner_payload
    assert "use_coords" not in inner_payload
    assert "use_order" not in inner_payload


@pytest.mark.asyncio
async def test_llm2pic_generation_service_dispatches_newapi_nai(monkeypatch: pytest.MonkeyPatch) -> None:
    """newapi_nai 应通过统一编排服务调度到专用客户端实现。"""

    from plugins.CharTyr_MaiBot_LLM2pic.generation_service import ImageGenerationRequest, generate_image

    client = SimpleNamespace()
    client.get_config = lambda path, default=None: default
    client._build_final_prompt = lambda prompt, model_config=None: prompt

    captured: dict[str, Any] = {}

    def fake_newapi_request(**kwargs: Any) -> tuple[bool, str]:
        captured.update(kwargs)
        return True, "iVBORw0KGgo="

    client._make_newapi_nai_request = fake_newapi_request
    client._make_gradio_image_request = lambda **kwargs: (False, "unexpected")
    client._make_sd_api_request = lambda **kwargs: (False, "unexpected")
    client._make_regex_url_request = lambda **kwargs: (False, "unexpected")
    client._make_novelai_request = lambda **kwargs: (False, "unexpected")
    client._make_http_image_request = lambda **kwargs: (False, "unexpected")

    result = await generate_image(
        plugin_config={
            "anime": {
                "enabled": True,
                "api_type": "newapi_nai",
                "base_url": "https://api.tuercha.com/v1",
                "api_key": "test-key",
                "model_name": "nai-diffusion-4-5-full",
                "newapi_nai_size": "square",
            }
        },
        client=client,
        request=ImageGenerationRequest(prompt="1girl, solo", manual_style="anime"),
    )

    assert result.success is True
    assert result.result == "iVBORw0KGgo="
    assert result.api_type == "newapi_nai"
    assert captured["base_url"] == "https://api.tuercha.com/v1"
    assert captured["api_key"] == "test-key"
    assert captured["model"] == "nai-diffusion-4-5-full"
    assert captured["params"]["size"] == "square"
    assert captured["characters"] is None


@pytest.mark.asyncio
async def test_llm2pic_generation_service_uses_global_prompt_for_newapi_characters() -> None:
    """NewAPI characters[] 路径应只把全局 tag 放入 prompt。"""

    from plugins.CharTyr_MaiBot_LLM2pic.generation_service import ImageGenerationRequest, generate_image

    client = SimpleNamespace()
    client.get_config = lambda path, default=None: default
    client._build_final_prompt = lambda prompt, model_config=None: f"{model_config['custom_prompt_add']} {prompt}"

    captured: dict[str, Any] = {}

    def fake_newapi_request(**kwargs: Any) -> tuple[bool, str]:
        captured.update(kwargs)
        return True, "iVBORw0KGgo="

    client._make_newapi_nai_request = fake_newapi_request
    client._make_gradio_image_request = lambda **kwargs: (False, "unexpected")
    client._make_sd_api_request = lambda **kwargs: (False, "unexpected")
    client._make_regex_url_request = lambda **kwargs: (False, "unexpected")
    client._make_novelai_request = lambda **kwargs: (False, "unexpected")
    client._make_http_image_request = lambda **kwargs: (False, "unexpected")

    result = await generate_image(
        plugin_config={
            "anime": {
                "enabled": True,
                "api_type": "newapi_nai",
                "base_url": "https://api.tuercha.com/v1",
                "api_key": "test-key",
                "model_name": "nai-diffusion-4-5-full",
                "custom_prompt_add": "artist tags",
            }
        },
        client=client,
        request=ImageGenerationRequest(
            prompt="2girls, indoor, year 2025,\nchar1:girl, source#hugging,\nchar2:girl, target#hugged,",
            global_prompt="2girls, indoor, year 2025",
            characters=[
                {"prompt": "girl, source#hugging", "position": "B3"},
                {"prompt": "girl, target#hugged", "position": "D3"},
            ],
            aspect="landscape",
            manual_style="anime",
        ),
    )

    assert result.success is True
    assert result.final_prompt == "artist tags 2girls, indoor, year 2025,\nchar1:girl, source#hugging,\nchar2:girl, target#hugged,"
    assert captured["prompt"] == "artist tags 2girls, indoor, year 2025"
    assert captured["characters"] == [
        {"prompt": "girl, source#hugging", "position": "B3"},
        {"prompt": "girl, target#hugged", "position": "D3"},
    ]
    assert captured["params"]["size"] == "landscape"


@pytest.mark.asyncio
async def test_llm2pic_newapi_nai_uses_grouped_endpoint_config() -> None:
    """同一风格下应只读取当前 api_type 对应的端点分组参数，避免和 regex_url 混用。"""

    from plugins.CharTyr_MaiBot_LLM2pic.generation_service import ImageGenerationRequest, generate_image

    client = SimpleNamespace()
    client.get_config = lambda path, default=None: default
    client._build_final_prompt = lambda prompt, model_config=None: f"{model_config['custom_prompt_add']} {prompt}"

    captured: dict[str, Any] = {}

    def fake_newapi_request(**kwargs: Any) -> tuple[bool, str]:
        captured.update(kwargs)
        return True, "iVBORw0KGgo="

    client._make_newapi_nai_request = fake_newapi_request
    client._make_gradio_image_request = lambda **kwargs: (False, "unexpected")
    client._make_sd_api_request = lambda **kwargs: (False, "unexpected")
    client._make_regex_url_request = lambda **kwargs: (False, "unexpected")
    client._make_novelai_request = lambda **kwargs: (False, "unexpected")
    client._make_http_image_request = lambda **kwargs: (False, "unexpected")

    result = await generate_image(
        plugin_config={
            "anime": {
                "enabled": True,
                "api_type": "newapi_nai",
                "base_url": "https://old-regex.example/generate?tag=$1&steps=28",
                "custom_prompt_add": "old regex prompt add",
                "regex_url": {
                    "base_url": "https://regex.example/generate?tag=$1&artist=old-artist",
                },
                "newapi_nai": {
                    "base_url": "https://api.tuercha.com/v1",
                    "api_key": "newapi-key",
                    "model_name": "nai-diffusion-4-5-full",
                    "custom_prompt_add": "newapi artist tags",
                    "negative_prompt": "newapi negative",
                    "size": "portrait",
                    "steps": 23,
                    "scale": 5,
                    "sampler": "k_euler_ancestral",
                    "max_tokens": 100000,
                },
            }
        },
        client=client,
        request=ImageGenerationRequest(prompt="1girl, solo", manual_style="anime"),
    )

    assert result.success is True
    assert result.final_prompt == "newapi artist tags 1girl, solo"
    assert captured["base_url"] == "https://api.tuercha.com/v1"
    assert captured["api_key"] == "newapi-key"
    assert captured["params"]["negative_prompt"] == "newapi negative"
    assert captured["params"]["steps"] == 23


def test_llm2pic_draw_guard_treats_plain_mention_as_proactive() -> None:
    """仅 @/提到东雪莲而没有出图动词时，不应按明确出图请求放行。"""

    plugin = _load_llm2pic_plugin()
    plugin._last_guarded_draw_at["group-1"] = 1000.0

    import plugins.CharTyr_MaiBot_LLM2pic.plugin as plugin_module

    original_time = plugin_module.time.time
    plugin_module.time.time = lambda: 1100.0
    try:
        allowed, category, error = plugin._assess_draw_guard(
            plugin_config={
                "generation_guard": {
                    "enabled": True,
                    "pending_lock_enabled": True,
                    "negative_intent_block_enabled": True,
                    "explicit_request_min_interval_seconds": 30,
                    "proactive_min_interval_seconds": 240,
                }
            },
            stream_id="group-1",
            description="东雪莲比奶茶牛逼吗",
            chat_messages="群友: @东雪莲 明前奶绿和你哪个牛逼",
            selfie_mode=False,
        )
    finally:
        plugin_module.time.time = original_time

    assert allowed is False
    assert category == "blocked"
    assert error == "未检测到用户明确要求生成图片"


def test_llm2pic_draw_guard_keeps_real_draw_request_explicit() -> None:
    """包含明确出图动词的请求仍按明确出图请求处理。"""

    plugin = _load_llm2pic_plugin()
    plugin._last_guarded_draw_at["group-2"] = 1000.0

    import plugins.CharTyr_MaiBot_LLM2pic.plugin as plugin_module

    original_time = plugin_module.time.time
    plugin_module.time.time = lambda: 1100.0
    try:
        allowed, category, error = plugin._assess_draw_guard(
            plugin_config={
                "generation_guard": {
                    "enabled": True,
                    "pending_lock_enabled": True,
                    "negative_intent_block_enabled": True,
                    "explicit_request_min_interval_seconds": 30,
                    "proactive_min_interval_seconds": 240,
                }
            },
            stream_id="group-2",
            description="画一个鸭子坐的莲莲",
            chat_messages="群友: @东雪莲 生成一个鸭子坐的东雪莲",
            selfie_mode=False,
        )
    finally:
        plugin_module.time.time = original_time

    assert allowed is True
    assert category == "explicit"
    assert error == ""


@pytest.mark.asyncio
async def test_llm2pic_openai_uses_grouped_endpoint_config() -> None:
    """openai 端点也应优先读取 [style.openai] 分组参数。"""

    from plugins.CharTyr_MaiBot_LLM2pic.generation_service import ImageGenerationRequest, generate_image

    client = SimpleNamespace()
    client.get_config = lambda path, default=None: default
    client._build_final_prompt = lambda prompt, model_config=None: f"{model_config['custom_prompt_add']} {prompt}"

    captured: dict[str, Any] = {}

    def fake_openai_request(**kwargs: Any) -> tuple[bool, str]:
        captured.update(kwargs)
        return True, "https://example.com/image.png"

    client._make_http_image_request = fake_openai_request
    client._make_newapi_nai_request = lambda **kwargs: (False, "unexpected")
    client._make_gradio_image_request = lambda **kwargs: (False, "unexpected")
    client._make_sd_api_request = lambda **kwargs: (False, "unexpected")
    client._make_regex_url_request = lambda **kwargs: (False, "unexpected")
    client._make_novelai_request = lambda **kwargs: (False, "unexpected")

    result = await generate_image(
        plugin_config={
            "edit": {
                "enabled": True,
                "api_type": "openai",
                "base_url": "https://legacy.example/v1",
                "api_key": "legacy-key",
                "model_name": "legacy-model",
                "custom_prompt_add": "legacy prompt add",
                "openai": {
                    "base_url": "https://openai-compatible.example/v1",
                    "api_key": "openai-key",
                    "model_name": "gpt-image-2",
                    "size": "1024x1024",
                    "custom_prompt_add": "openai prompt add",
                },
            }
        },
        client=client,
        request=ImageGenerationRequest(prompt="make it anime", manual_style="edit", input_image_base64="iVBORw0KGgo="),
    )

    assert result.success is True
    assert result.final_prompt == "openai prompt add make it anime"
    assert captured["base_url"] == "https://openai-compatible.example/v1"
    assert captured["api_key"] == "openai-key"
    assert captured["model"] == "gpt-image-2"
    assert captured["size"] == "1024x1024"
    assert captured["input_image_base64"] == "iVBORw0KGgo="


@pytest.mark.asyncio
async def test_llm2pic_non_openai_endpoints_use_grouped_config() -> None:
    """gradio、sd_api、novelai、regex_url 均应读取各自分组配置。"""

    from plugins.CharTyr_MaiBot_LLM2pic.generation_service import ImageGenerationRequest, generate_image

    async def run_case(api_type: str, endpoint_group: dict[str, Any], expected: dict[str, Any]) -> dict[str, Any]:
        client = SimpleNamespace()
        client.get_config = lambda path, default=None: default
        client._build_final_prompt = lambda prompt, model_config=None: f"{model_config['custom_prompt_add']} {prompt}"
        captured: dict[str, Any] = {}

        def capture(**kwargs: Any) -> tuple[bool, str]:
            captured.update(kwargs)
            return True, "iVBORw0KGgo="

        client._make_gradio_image_request = capture if api_type == "gradio" else lambda **kwargs: (False, "unexpected")
        client._make_sd_api_request = capture if api_type == "sd_api" else lambda **kwargs: (False, "unexpected")
        client._make_novelai_request = capture if api_type == "novelai" else lambda **kwargs: (False, "unexpected")
        client._make_regex_url_request = capture if api_type == "regex_url" else lambda **kwargs: (False, "unexpected")
        client._make_newapi_nai_request = lambda **kwargs: (False, "unexpected")
        client._make_http_image_request = lambda **kwargs: (False, "unexpected")

        result = await generate_image(
            plugin_config={
                "anime": {
                    "enabled": True,
                    "api_type": api_type,
                    "base_url": "https://legacy.example",
                    "api_key": "legacy-key",
                    "custom_prompt_add": "legacy prompt add",
                    api_type: endpoint_group,
                }
            },
            client=client,
            request=ImageGenerationRequest(prompt="1girl, solo", manual_style="anime"),
        )

        assert result.success is True
        assert result.final_prompt == expected["final_prompt"]
        return captured

    gradio = await run_case(
        "gradio",
        {
            "base_url": "https://gradio.example",
            "custom_prompt_add": "gradio prompt add",
            "resolution": "720x1280 ( 9:16 )",
            "steps": 9,
            "shift": 4,
            "timeout": 130,
        },
        {"final_prompt": "gradio prompt add 1girl, solo"},
    )
    assert gradio["base_url"] == "https://gradio.example"
    assert gradio["gradio_params"] == {
        "resolution": "720x1280 ( 9:16 )",
        "steps": 9,
        "shift": 4,
        "timeout": 130,
    }

    sd_api = await run_case(
        "sd_api",
        {
            "base_url": "https://sd.example",
            "api_key": "sd-key",
            "custom_prompt_add": "sd prompt add",
            "negative_prompt": "sd negative",
            "width": 832,
            "height": 1216,
            "steps": 28,
            "cfg": 7.5,
            "model_index": 9,
            "seed": 123,
        },
        {"final_prompt": "sd prompt add 1girl, solo"},
    )
    assert sd_api["base_url"] == "https://sd.example"
    assert sd_api["api_key"] == "sd-key"
    assert sd_api["sd_params"]["negative_prompt"] == "sd negative"
    assert sd_api["sd_params"]["seed"] == 123

    novelai = await run_case(
        "novelai",
        {
            "api_key": "nai-key",
            "custom_prompt_add": "nai prompt add",
            "model": "nai-diffusion-4-5-full",
            "width": 832,
            "height": 1216,
            "steps": 23,
            "scale": 5,
            "sampler": "k_euler_ancestral",
            "negative_prompt": "nai negative",
            "seed": 456,
            "timeout": 160,
        },
        {"final_prompt": "nai prompt add 1girl, solo"},
    )
    assert novelai["api_key"] == "nai-key"
    assert novelai["novelai_params"]["negative_prompt"] == "nai negative"
    assert novelai["novelai_params"]["seed"] == 456

    regex_url = await run_case(
        "regex_url",
        {
            "base_url": "https://regex.example/generate?tag=$1&artist=artist-tags",
            "custom_prompt_add": "regex prompt add",
        },
        {"final_prompt": "regex prompt add 1girl, solo"},
    )
    assert regex_url["url_template"] == "https://regex.example/generate?tag=$1&artist=artist-tags"
