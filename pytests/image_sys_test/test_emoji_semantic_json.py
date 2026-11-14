from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from src.emoji_system import semantic_match


JSON = '{"emotion_tags": ["开心"], "content_tags": ["猫"]}'


@pytest.mark.parametrize("response", [
    JSON, "  " + JSON + "\n```\n", JSON + "\r\n```  ",
    "```json\n" + JSON + "\n```", "```\n" + JSON + "\n```",
])
def test_emoji_tags_accept_only_supported_wrappers(response):
    tags = semantic_match._parse_emoji_tags(response)
    assert tags.emotion_tags == ["开心"]
    assert tags.content_tags == ["猫"]


@pytest.mark.parametrize("response", [
    '{"emotion_tags": [], "content_tags": ["猫"]\n```',
    JSON + "\n```\nextra", JSON + "\n```json", JSON + "\n```\n```",
    JSON + JSON + "\n```", "prefix\n" + JSON + "\n```",
    '{"emotion_tags": [], "content_tags": []}\n```',
    '{"emotion_tags": "开心", "content_tags": ["猫"]}\n```',
])
def test_emoji_tags_reject_malformed_or_invalid_output(response):
    with pytest.raises(ValidationError):
        semantic_match._parse_emoji_tags(response)


@pytest.mark.asyncio
async def test_backfill_saves_tags_from_orphan_fence_without_real_model(monkeypatch, tmp_path):
    monkeypatch.setattr(semantic_match, "_index_path", tmp_path / "emoji.sqlite3")
    monkeypatch.setattr(semantic_match, "_is_vlm_task_configured", lambda: True)
    analyze = AsyncMock(return_value=JSON + "\n```")
    monkeypatch.setattr(semantic_match.emoji_manager, "analyze_emoji_image", analyze)
    emoji = SimpleNamespace(file_hash="test-hash")
    await semantic_match._index_emoji(emoji, None)
    assert semantic_match.get_emoji_tags("test-hash").content_tags == ["猫"]
    analyze.assert_awaited_once_with(emoji, "emoji_grouped_tags")
