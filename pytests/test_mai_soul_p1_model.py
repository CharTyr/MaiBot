"""Mai-Soul-Engine P1 三观生长（dev）数据模型与 WorldviewService 冒烟测试。

验证：
- soul.db schema 能建出 P1 新表（soul_context_slices / soul_mood_state / soul_thought_edges）；
- 旧版 trait 表能就地迁移补齐 ideology_layer / lifecycle_state 列；
- WorldviewService.apply_layer_caps_to_deltas / record_local_slice / 衰减情绪逻辑正确；
- create_crystallized_trait 接受 layer/lifecycle 并能读取。
"""

from __future__ import annotations

import importlib
import sqlite3
from pathlib import Path
from typing import Any

import pytest

PLUGIN_DIR = Path("plugins/CharTyr_Mai-Soul-Engine")


def _import_soul_submodule(name: str) -> Any:
    if not PLUGIN_DIR.is_dir():
        pytest.skip("CharTyr_Mai-Soul-Engine 插件目录不存在")
    return importlib.import_module(f"plugins.CharTyr_Mai-Soul-Engine.{name}")


@pytest.fixture
def soul_db(tmp_path: Path) -> Any:
    im = _import_soul_submodule("models.ideology_model")
    im.init_db(tmp_path / "soul.db")
    yield im
    im.close_db()


def test_p1_tables_created(soul_db: Any) -> None:
    conn = sqlite3.connect(str(soul_db._db_path))  # type: ignore[attr-defined]
    rows = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    conn.close()
    assert "soul_context_slices" in rows
    assert "soul_mood_state" in rows
    assert "soul_thought_edges" in rows


def test_trait_layer_migration_and_roundtrip(soul_db: Any) -> None:
    soul_db.create_crystallized_trait(
        trait_id="t1",
        stream_id="",
        seed_id="s1",
        name="boundary",
        question="边界感",
        thought="我重视边界感",
        tags_json='["边界"]',
        confidence=80,
        evidence_json="[]",
        spectrum_impact_json='{"economic": 1}',
        ideology_layer="values",
        lifecycle_state="active",
    )
    trait = soul_db.get_crystallized_trait_by_id("t1")
    assert trait is not None
    assert trait.ideology_layer == "values"
    assert trait.lifecycle_state == "active"

    counts = soul_db.count_traits_by_layer()
    assert counts.get("values") == 1


def test_worldview_service_layer_caps() -> None:
    service_mod = _import_soul_submodule("worldview.service")
    cfg = service_mod.WorldviewConfigView(p1_enabled=True, values_max_delta=2, worldview_max_delta=4, conduct_max_delta=6)
    wv = service_mod.WorldviewService(cfg)

    # 价值观维（sincerity）被压到 2
    capped = wv.apply_layer_caps_to_deltas({"sincerity": 9, "engagement": 9, "closeness": 9, "directness": 9}, evolution_rate=10)
    assert capped["sincerity"] == 2
    assert capped["engagement"] == 4
    assert capped["closeness"] == 6
    assert capped["directness"] == 6

    # 关闭 P1 时退化为 evolution_rate clamp
    cfg2 = service_mod.WorldviewConfigView(p1_enabled=False)
    capped2 = service_mod.WorldviewService(cfg2).apply_layer_caps_to_deltas(
        {"sincerity": 99, "engagement": 99, "closeness": 99, "directness": 99}, evolution_rate=5
    )
    assert all(v == 5 for v in capped2.values())


def test_slice_upsert_and_mood(soul_db: Any) -> None:
    soul_db.upsert_context_slice("group", "qq:1:group", 1, 1, 1, 1, 10)
    soul_db.upsert_context_slice("group", "qq:1:group", 1, 1, 1, 1, 10)
    row = soul_db.get_context_slice("group", "qq:1:group")
    assert row is not None
    assert row.sincerity_offset == 2
    assert row.sample_count == 20

    mood = soul_db.get_or_create_mood("global")
    mood.valence = 2
    soul_db.save_mood(mood)
    again = soul_db.get_or_create_mood("global")
    assert again.valence == 2


def test_seed_context_json_column_and_roundtrip(soul_db: Any) -> None:
    """种子表 context_json 列存在，且 create → get roundtrip 保留上下文。"""
    # 列存在性
    conn = sqlite3.connect(str(soul_db._db_path))  # type: ignore[attr-defined]
    cols = {r[1] for r in conn.execute("PRAGMA table_info(soul_thought_seeds)").fetchall()}
    conn.close()
    assert "context_json" in cols

    # create → get roundtrip
    soul_db.create_thought_seed(
        seed_id="ctx1",
        stream_id="qq:1:group",
        seed_type="真诚与虚伪的冲突",
        event="群里有人装腔作势被拆穿",
        intensity=80,
        confidence=75,
        evidence_json='["A: 我觉得应该真实一点"]',
        reasoning="涉及真诚价值观",
        potential_impact_json='{"sincerity": 2}',
        context_json='["A: 我觉得应该真实一点", "B: 但有时候场面也很重要", "C: 说白了就是装"]',
    )
    seed = soul_db.get_thought_seed_by_id("ctx1")
    assert seed is not None
    assert "context_json" in seed.__dict__
    import json

    ctx = json.loads(seed.context_json)
    assert len(ctx) == 3
    assert "A: 我觉得应该真实一点" in ctx[0]


def test_evidence_context_matching() -> None:
    """_match_evidence_to_context 能模糊匹配 evidence 到原始消息行并取上下文窗口。"""
    sm = _import_soul_submodule("thought.seed_manager")

    msg_lines = [
        "张三: 大家早上好",
        "李四: 早早早",
        "张三: 我觉得做人要真诚，别整天装腔作势",
        "李四: 但有时候场面也很重要吧",
        "王五: 说白了就是装，大家都心知肚明",
        "张三: 那也不能太虚伪了",
        "李四: 凡事有度",
        "王五: 对，差不多就行",
    ]
    evidence = ["张三: 我觉得做人要真诚", "王五: 说白了就是装"]

    context = sm._match_evidence_to_context(evidence, msg_lines)
    # 应该匹配到 idx=2 和 idx=4，各自 ±2 条 → idx 0,1,2,3,4,5,6
    assert len(context) > 0
    assert any("做人要真诚" in line for line in context)
    assert any("说白了就是装" in line for line in context)
    # 上下文窗口应该包含匹配行前后的消息
    assert any("早早早" in line for line in context)  # idx 1, 在 idx 2 的窗口内
    assert any("凡事有度" in line for line in context)  # idx 6, 在 idx 4 的窗口内

    # 无匹配时返回空列表
    no_match = sm._match_evidence_to_context(["完全不存在的内容xyz123"], msg_lines)
    assert no_match == []

    # 空输入
    assert sm._match_evidence_to_context([], msg_lines) == []
    assert sm._match_evidence_to_context(evidence, []) == []


def test_seed_status_not_deleted(soul_db: Any) -> None:
    """P0-12: 种子审核后标记状态而非删除，保留审计链。"""
    soul_db.create_thought_seed(
        seed_id="audit1",
        stream_id="",
        seed_type="真诚与虚伪的冲突",
        event="测试事件",
        intensity=80,
        confidence=75,
        evidence_json="[]",
        reasoning="测试",
        potential_impact_json="{}",
        context_json="[]",
    )
    # approve → 标记 approved，记录仍在
    assert soul_db.update_seed_status("audit1", "approved") is True
    seed = soul_db.get_thought_seed_by_id("audit1")
    assert seed is not None
    assert seed.status == "approved"

    # reject → 标记 rejected，记录仍在
    soul_db.create_thought_seed(
        seed_id="audit2", stream_id="", seed_type="测试", event="e",
        intensity=80, confidence=75, evidence_json="[]", reasoning="r",
        potential_impact_json="{}", context_json="[]",
    )
    assert soul_db.update_seed_status("audit2", "rejected") is True
    seed2 = soul_db.get_thought_seed_by_id("audit2")
    assert seed2 is not None
    assert seed2.status == "rejected"


def test_seed_ttl_expiry(soul_db: Any) -> None:
    """P0-2: 超龄 pending 种子自动过期。"""
    from datetime import timedelta as _td

    # 创建一个"很久以前"的 pending 种子
    soul_db.create_thought_seed(
        seed_id="old1", stream_id="", seed_type="测试", event="旧种子",
        intensity=80, confidence=75, evidence_json="[]", reasoning="r",
        potential_impact_json="{}", context_json="[]",
    )
    # 手动把 created_at 改到 10 天前
    conn = sqlite3.connect(str(soul_db._db_path))  # type: ignore[attr-defined]
    old_time = (soul_db.datetime.now() - _td(days=10)).isoformat()  # type: ignore[attr-defined]
    conn.execute("UPDATE soul_thought_seeds SET created_at = ? WHERE seed_id = ?", (old_time, "old1"))
    conn.commit()
    conn.close()

    # TTL=168h(7天) → 10天前的种子应过期
    expired = soul_db.expire_old_pending_seeds(168.0)
    assert expired == 1
    seed = soul_db.get_thought_seed_by_id("old1")
    assert seed is not None
    assert seed.status == "expired"

    # TTL=0 → 不过期
    soul_db.create_thought_seed(
        seed_id="fresh1", stream_id="", seed_type="测试", event="新种子",
        intensity=80, confidence=75, evidence_json="[]", reasoning="r",
        potential_impact_json="{}", context_json="[]",
    )
    assert soul_db.expire_old_pending_seeds(0) == 0


def test_trait_ttl_expiry(soul_db: Any) -> None:
    """P0-4: 长期未强化的 active trait 自动过期并禁用注入。"""
    from datetime import timedelta as _td

    # 创建一个 active trait（很久以前）
    soul_db.create_crystallized_trait(
        trait_id="trait_old", stream_id="", seed_id="", name="old",
        question="q", thought="t", tags_json="[]", confidence=80,
        evidence_json="[]", spectrum_impact_json="{}",
        ideology_layer="conduct", lifecycle_state="active",
    )
    conn = sqlite3.connect(str(soul_db._db_path))  # type: ignore[attr-defined]
    old_time = (soul_db.datetime.now() - _td(days=100)).isoformat()  # type: ignore[attr-defined]
    conn.execute("UPDATE soul_crystallized_traits SET created_at = ? WHERE trait_id = ?", (old_time, "trait_old"))
    conn.commit()
    conn.close()

    # 创建一个 strengthened trait（很久以前）——不应过期
    soul_db.create_crystallized_trait(
        trait_id="trait_strong", stream_id="", seed_id="", name="strong",
        question="q", thought="t", tags_json="[]", confidence=80,
        evidence_json="[]", spectrum_impact_json="{}",
        ideology_layer="conduct", lifecycle_state="strengthened",
    )
    conn = sqlite3.connect(str(soul_db._db_path))  # type: ignore[attr-defined]
    conn.execute("UPDATE soul_crystallized_traits SET created_at = ? WHERE trait_id = ?", (old_time, "trait_strong"))
    conn.commit()
    conn.close()

    # TTL=90天 → 100天前的 active 应过期，strengthened 不受影响
    expired = soul_db.expire_old_traits(90)
    assert expired == 1

    old_trait = soul_db.get_crystallized_trait_by_id("trait_old")
    assert old_trait is not None
    assert old_trait.lifecycle_state == "expired"
    assert old_trait.enabled is False

    strong_trait = soul_db.get_crystallized_trait_by_id("trait_strong")
    assert strong_trait is not None
    assert strong_trait.lifecycle_state == "strengthened"
    assert strong_trait.enabled is True

    # TTL=0 → 不过期
    assert soul_db.expire_old_traits(0) == 0


def test_trait_quality_score() -> None:
    """P2-7: trait 质量分综合 confidence 与生命周期状态。"""
    injector = _import_soul_submodule("components.ideology_injector")

    class _T:
        def __init__(self, confidence, lifecycle_state):
            self.confidence = confidence
            self.lifecycle_state = lifecycle_state

    # strengthened 加成 0.3
    assert injector._trait_quality_score(_T(80, "strengthened")) == pytest.approx(0.8 + 0.3)
    # active 无加成
    assert injector._trait_quality_score(_T(80, "active")) == pytest.approx(0.8)
    # weakened 衰减 0.3
    assert injector._trait_quality_score(_T(80, "weakened")) == pytest.approx(0.8 - 0.3)
    # 高 confidence strengthened 应高于低 confidence active
    assert injector._trait_quality_score(_T(90, "strengthened")) > injector._trait_quality_score(_T(50, "active"))


def test_layer_summary_excludes_selected(soul_db: Any) -> None:
    """P2-6: 层摘要排除已在详细注入块中的 trait。"""
    service_mod = _import_soul_submodule("worldview.service")
    cfg = service_mod.WorldviewConfigView(p1_enabled=True)
    wv = service_mod.WorldviewService(cfg)

    soul_db.create_crystallized_trait(
        trait_id="sel1", stream_id="", seed_id="", name="n1",
        question="q1", thought="我重视边界感", tags_json="[]", confidence=80,
        evidence_json="[]", spectrum_impact_json="{}",
        ideology_layer="values", lifecycle_state="active",
    )
    soul_db.create_crystallized_trait(
        trait_id="sel2", stream_id="", seed_id="", name="n2",
        question="q2", thought="我喜欢热闹的群", tags_json="[]", confidence=80,
        evidence_json="[]", spectrum_impact_json="{}",
        ideology_layer="worldview", lifecycle_state="active",
    )

    # 不排除：两个 thought 都出现
    full = wv.build_layer_trait_summary("")
    assert "边界感" in full
    assert "热闹的群" in full

    # 排除 sel1：边界感不再出现
    excluded = wv.build_layer_trait_summary("", exclude_trait_ids={"sel1"})
    assert "边界感" not in excluded
    assert "热闹的群" in excluded


def test_seed_dedup_signature() -> None:
    """P2-3: 种子签名生成 + 去重判断。"""
    sm = _import_soul_submodule("thought.seed_manager")

    manager = sm.ThoughtSeedManager({"seed_dedup_threshold": 0.82})

    # 签名归一化：大小写、多空格、换行
    sig1 = manager._seed_signature("真诚冲突", "有人  装腔\n作势", "涉及真诚")
    assert "  " not in sig1
    assert "\n" not in sig1
    assert sig1 == sig1.casefold()

    # 相同内容签名一致
    sig2 = manager._seed_signature("真诚冲突", "有人 装腔 作势", "涉及真诚")
    assert sig1 == sig2

    # 阈值=0 时关闭去重
    manager_off = sm.ThoughtSeedManager({"seed_dedup_threshold": 0.0})
    assert manager_off._is_duplicate_pending_seed({"type": "x", "event": "y", "reasoning": "z"}, "") is False


def test_p3_command_handlers_exist() -> None:
    """P3-9/10: 新增命令 handler 可导入。"""
    tc = _import_soul_submodule("components.thought_commands")
    assert callable(tc.handle_seed_detail)
    assert callable(tc.handle_trait_detail)
    assert callable(tc.handle_seed_reject_all)


def test_p3_thought_types_referenced() -> None:
    """P3-13: THOUGHT_TYPES 不再是死代码，已对齐社交轴。"""
    sm = _import_soul_submodule("thought.seed_manager")
    assert isinstance(sm.THOUGHT_TYPES, dict)
    assert "真诚与虚伪的冲突" in sm.THOUGHT_TYPES
    # 旧政治轴类型应已移除
    assert "道德审判" not in sm.THOUGHT_TYPES
    assert "权力质疑" not in sm.THOUGHT_TYPES
