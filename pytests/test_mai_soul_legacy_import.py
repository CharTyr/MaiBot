"""Mai-Soul-Engine 旧版宿主 DB → 插件 soul.db 迁移（仅 migration 模块，不启 Runner）。"""

from __future__ import annotations

import importlib
import json
import sqlite3
from pathlib import Path

import pytest

PLUGIN_DIR = Path("plugins/CharTyr_Mai-Soul-Engine")


def _import_soul_submodule(name: str):
    if not PLUGIN_DIR.is_dir():
        pytest.skip("CharTyr_Mai-Soul-Engine 插件目录不存在")
    return importlib.import_module(f"plugins.CharTyr_Mai-Soul-Engine.{name}")


def _seed_legacy_host_db(host_db: Path) -> None:
    host_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(host_db))
    conn.executescript(
        """
        CREATE TABLE soul_ideology_spectrum (
            scope_id TEXT PRIMARY KEY, sincerity INTEGER, engagement INTEGER,
            closeness INTEGER, directness INTEGER, last_sincerity_dir INTEGER,
            last_engagement_dir INTEGER, last_closeness_dir INTEGER, last_directness_dir INTEGER,
            initialized INTEGER, last_evolution TEXT, updated_at TEXT);
        CREATE TABLE soul_thought_seeds (
            seed_id TEXT PRIMARY KEY, stream_id TEXT, seed_type TEXT, event TEXT,
            intensity INTEGER, confidence INTEGER, evidence_json TEXT, reasoning TEXT,
            potential_impact_json TEXT, created_at TEXT, status TEXT);
        CREATE TABLE soul_crystallized_traits (
            trait_id TEXT PRIMARY KEY, stream_id TEXT, seed_id TEXT, name TEXT,
            question TEXT, thought TEXT, tags_json TEXT, confidence INTEGER,
            evidence_json TEXT, spectrum_impact_json TEXT, created_at TEXT,
            enabled INTEGER, deleted INTEGER);
        INSERT INTO soul_ideology_spectrum VALUES (
            'global', 60, 40, 55, 45, 1, -1, 0, 0, 1, '2025-01-01T00:00:00', '2025-01-02T00:00:00');
        INSERT INTO soul_thought_seeds VALUES (
            'seed_abc', 'stream1', '道德审判', '某事件', 85, 75, '[]', '原因', '{}',
            '2025-01-01T00:00:00', 'pending');
        INSERT INTO soul_crystallized_traits VALUES (
            'trait_xyz', '', '', '测试', '问', '想法', '[]', 80, '[]', '{}',
            '2025-01-01T00:00:00', 1, 0);
        """
    )
    conn.commit()
    conn.close()


@pytest.fixture
def migration_workspace(tmp_path: Path):
    project_root = tmp_path / "maibot_root"
    project_root.mkdir()
    host_db = project_root / "data" / "MaiBot.db"
    _seed_legacy_host_db(host_db)
    plugin_data = tmp_path / "plugin_data"
    plugin_data.mkdir()
    yield project_root, plugin_data
    # tmp_path 由 pytest 清理


def test_legacy_import_copies_tables_and_reads_via_model(migration_workspace) -> None:
    project_root, plugin_data = migration_workspace
    legacy = _import_soul_submodule("migration.legacy_import")
    summary = legacy.run_legacy_import(plugin_data, project_root)

    assert summary.get("legacy_imported") is True
    assert summary["tables_imported"]["soul_ideology_spectrum"] == 1
    assert summary["tables_imported"]["soul_thought_seeds"] == 1
    assert summary["tables_imported"]["soul_crystallized_traits"] == 1

    ideology = _import_soul_submodule("models.ideology_model")
    spec = ideology.get_or_create_spectrum("global")
    assert spec.sincerity == 60
    assert spec.engagement == 40
    assert spec.initialized is True


def test_legacy_import_is_idempotent(migration_workspace) -> None:
    project_root, plugin_data = migration_workspace
    legacy = _import_soul_submodule("migration.legacy_import")
    first = legacy.run_legacy_import(plugin_data, project_root)
    second = legacy.run_legacy_import(plugin_data, project_root)

    assert first.get("legacy_imported") is True
    assert second.get("legacy_imported") is True
    state_path = plugin_data / "migration_state.json"
    assert state_path.is_file()
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state.get("legacy_imported") is True


def test_legacy_import_skips_when_no_host_db(tmp_path: Path) -> None:
    legacy = _import_soul_submodule("migration.legacy_import")
    project_root = tmp_path / "empty_root"
    project_root.mkdir()
    plugin_data = tmp_path / "plugin_data"
    plugin_data.mkdir()

    summary = legacy.run_legacy_import(plugin_data, project_root)
    assert summary.get("legacy_imported") is False
    assert "errors" in summary or summary.get("tables_imported", {}) == {}