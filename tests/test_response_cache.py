"""Response cache (section 5.2): keyed by task, trial and complete request; written once."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_harness.contracts.v1.model_io import ModelResponse, TextPart
from agent_harness.contracts.v1.models import TokenUsage
from agent_harness.llm.cache import CacheCorrupt, ResponseCache
from agent_harness.llm.cache_key import cache_key


def response(text: str) -> ModelResponse:
    return ModelResponse(
        parts=(TextPart(kind="text", text=text),), finish_reason="STOP",
        tokens=TokenUsage(input=1, output=2, thinking=0), cache_hit=False,
        request_hash="a" * 64, provider_latency_s=0.5,
    )  # fmt: skip


def test_round_trip_and_key_separation(tmp_path: Path) -> None:
    cache = ResponseCache(tmp_path)
    key = cache_key("t-test-01", 1, {"model": "m", "contents": [1]})
    assert cache.get(key) is None
    cache.put(key, response("one"))
    assert cache.get(key) == response("one")
    for other in (cache_key("t-test-02", 1, {"model": "m", "contents": [1]}),
                  cache_key("t-test-01", 2, {"model": "m", "contents": [1]}),
                  cache_key("t-test-01", 1, {"model": "m", "contents": [2]})):  # fmt: skip
        assert cache.get(other) is None


def test_first_write_wins_and_nothing_secret_is_stored(tmp_path: Path) -> None:
    cache = ResponseCache(tmp_path)
    key = cache_key("t", 1, {"model": "m", "secret_like": "do-not-store-the-request"})
    cache.put(key, response("first"))
    cache.put(key, response("second"))
    assert cache.get(key) == response("first")
    files = list(tmp_path.rglob("*.json"))
    assert len(files) == 1 and "do-not-store" not in files[0].read_text(encoding="utf-8")
    assert not list(tmp_path.rglob("*.tmp"))


def test_a_file_under_the_wrong_key_is_refused(tmp_path: Path) -> None:
    cache = ResponseCache(tmp_path)
    key = cache_key("t", 1, {"model": "m"})
    cache.put(key, response("x"))
    path = next(tmp_path.rglob("*.json"))
    data = json.loads(path.read_text(encoding="utf-8")) | {"task_id": "other"}
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(CacheCorrupt):
        cache.get(key)
