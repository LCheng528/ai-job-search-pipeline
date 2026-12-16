"""Tests for the deterministic parts of the pipeline (no network, no API calls).

Run from the repo root: python -m pytest -q   (or: python tests/test_pipeline.py)
"""
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # so the script form finds job_pipeline

# screener imports the Anthropic SDK at module level; the pure helpers don't need it
sys.modules.setdefault("anthropic", types.SimpleNamespace(Anthropic=object))

from job_pipeline import scout, screener, state


def test_ids_are_stable_and_case_insensitive():
    a = scout._make_id("adzuna", "https://example.com/job/1")
    assert a == scout._make_id("adzuna", "HTTPS://EXAMPLE.COM/JOB/1")
    assert a != scout._make_id("adzuna", "https://example.com/job/2")
    assert a.startswith("adzuna_") and len(a) == len("adzuna_") + 10


def test_category_pages_are_rejected():
    assert scout._is_category_url("https://www.seek.com.au/ai-engineer-jobs/in-All-Sydney-NSW")
    assert not scout._is_category_url("https://www.seek.com.au/job/12345678")
    assert scout._is_category_url("")
    assert not scout._is_valid_adzuna_job({"company": " ", "url": "https://x.com/job/1"})


def test_job_type_inference():
    assert scout._infer_type("Machine Learning Intern", "") == "internship"
    assert scout._infer_type("Part-time Data Assistant", "") == "part_time"
    assert scout._infer_type("AI Engineer", "") == "full_time"


def test_block_rules_cover_every_filter():
    rules = screener._build_block_rules({
        "block_keywords": ["citizenship required"],
        "block_companies": ["Example Corp"],
        "block_fulltime_ongoing": True,
        "require_sydney_or_remote": True,
    })
    assert '"citizenship required"' in rules and '"Example Corp"' in rules
    assert "full-time" in rules and "Sydney" in rules


def test_model_reply_parsing_ignores_prose():
    reply = 'Here you go:\n[{"id": "a", "decision": "PASS", "reason": "ok"}]\nThanks'
    assert screener._parse_json_array(reply) == [{"id": "a", "decision": "PASS", "reason": "ok"}]


def test_batching():
    assert [len(b) for b in screener._batch(list(range(23)), 10)] == [10, 10, 3]


def test_mark_seen_dedupes():
    s = state.mark_seen({"seen_ids": ["b", "a"]}, ["a", "c"])
    assert s["seen_ids"] == ["a", "b", "c"] and s["last_run"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("all tests passed")
