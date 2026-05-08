from pathlib import Path
from typing import Any

import pytest

from src.plugin_runtime.runner.plugin_loader import PluginLoader


def _load_llm2pic_plugin() -> Any:
    """通过运行时加载器导入 LLM2PIC 插件，确保旧版兼容钩子生效。"""

    plugin_dir = Path("plugins/CharTyr_MaiBot_LLM2pic")
    loader = PluginLoader(host_version="1.0.0")
    discovered = loader._discover_single_candidate(plugin_dir)
    assert discovered is not None
    plugin_id, candidate = discovered
    meta = loader.load_candidate(plugin_id, candidate)
    assert meta is not None
    return meta.instance


@pytest.mark.asyncio
async def test_llm2pic_maps_legacy_concrete_model_name_to_runtime_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LLM2PIC 旧配置里的具体模型名应映射到当前运行时可用任务名。"""

    plugin = _load_llm2pic_plugin()

    from src.services import llm_service

    class _TaskConfig:
        def __init__(self, model_list: list[str]) -> None:
            self.model_list = model_list

    monkeypatch.setattr(
        llm_service,
        "get_available_models",
        lambda: {
            "planner": _TaskConfig(["legacy-concrete-model"]),
            "utils": _TaskConfig(["utility-model"]),
        },
    )
    plugin.set_plugin_config({"llm": {"model_name": "legacy-concrete-model"}})

    assert await plugin._ctx_get_llm_model_name() == "planner"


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
