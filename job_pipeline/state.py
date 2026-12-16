"""
Local JSON state for the job search loop.
Persists seen job IDs and last-run date across runs.
"""
import json
from datetime import date
from pathlib import Path

STATE_FILE = Path(__file__).resolve().parent.parent / "state" / "jobs_seen.json"


def load() -> dict:
    if STATE_FILE.exists():
        with open(STATE_FILE) as f:
            return json.load(f)
    return {"seen_ids": [], "last_run": None}


def save(state: dict) -> None:
    STATE_FILE.parent.mkdir(exist_ok=True)
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def mark_seen(state: dict, job_ids: list) -> dict:
    existing = set(state.get("seen_ids", []))
    existing.update(job_ids)
    state["seen_ids"] = sorted(existing)
    state["last_run"] = str(date.today())
    return state


def mark_keyword_refresh(state: dict) -> dict:
    state["last_keyword_refresh"] = str(date.today())
    return state
