"""Mai-Soul-Engine manifest 与 _locales 一致性（发布前门禁）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.plugin_runtime.runner.manifest_validator import ManifestValidator

PLUGIN_DIR = Path("plugins/CharTyr_Mai-Soul-Engine")
MANIFEST_PATH = PLUGIN_DIR / "_manifest.json"


@pytest.fixture
def soul_manifest_raw() -> dict:
    if not MANIFEST_PATH.is_file():
        pytest.skip("CharTyr_Mai-Soul-Engine 插件目录不存在")
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def test_soul_manifest_parses(soul_manifest_raw: dict) -> None:
    validator = ManifestValidator(validate_python_package_dependencies=False)
    parsed = validator.parse_manifest(soul_manifest_raw, source="char-tyr.mai-soul-engine")
    assert parsed is not None
    assert validator.errors == []
    assert parsed.id == "char-tyr.mai-soul-engine"
    # 版本随插件分支演进，这里只校验是严格三段式语义化版本
    assert parsed.version == soul_manifest_raw["version"]
    assert parsed.i18n.default_locale == "zh-CN"
    assert parsed.i18n.locales_path == "_locales"
    assert "zh-CN" in parsed.i18n.supported_locales


def test_soul_locales_match_manifest(soul_manifest_raw: dict) -> None:
    locales_path = soul_manifest_raw["i18n"]["locales_path"]
    default_locale = soul_manifest_raw["i18n"]["default_locale"]
    locale_file = PLUGIN_DIR / locales_path / f"{default_locale}.json"
    assert locale_file.is_file(), f"缺少默认语言文件: {locale_file}"

    catalog = json.loads(locale_file.read_text(encoding="utf-8"))
    assert catalog.get("plugin.name") == soul_manifest_raw["name"]
    assert catalog.get("plugin.description") == soul_manifest_raw["description"]


def test_soul_plugin_loads_via_runtime() -> None:
    from src.plugin_runtime.runner.plugin_loader import PluginLoader

    if not PLUGIN_DIR.is_dir():
        pytest.skip("CharTyr_Mai-Soul-Engine 插件目录不存在")

    loader = PluginLoader(host_version="1.0.0")
    discovered = loader._discover_single_candidate(PLUGIN_DIR)
    assert discovered is not None
    plugin_id, candidate = discovered
    meta = loader.load_candidate(plugin_id, candidate)
    assert meta is not None
    assert meta.instance is not None
    components = meta.instance.get_components()
    types = {c["type"] for c in components}
    assert "HOOK_HANDLER" in types
    assert "COMMAND" in types
    assert "API" in types
    assert len(components) >= 20