"""
keyword_generator.py — AI-driven search keyword generation.

Runs on a separate cadence (default: every 7 days). Uses Sonnet to reason over:
  1. The candidate's profile (target roles, skills, visa)
  2. Live market signals (broad Adzuna scan of what's currently posted)
  3. Past shortlist history (what scored 7+ before — positive signal)
  4. Search performance (which clusters produced signal vs noise)
  5. Calendar/season context (intern season, grad season, term dates)
  6. Static clusters already in config (to complement, not duplicate)

Output: state/generated_keywords.json (merged with static config by orchestrator)
Side effects: updates state/search_performance.json and state/shortlist_history.json
"""
import json
import logging
import os
import re
from datetime import date, timedelta
from pathlib import Path

import requests

log = logging.getLogger(__name__)

STATE_DIR = Path(__file__).parent / "state"
GENERATED_FILE = STATE_DIR / "generated_keywords.json"
PERFORMANCE_FILE = STATE_DIR / "search_performance.json"
HISTORY_FILE = STATE_DIR / "shortlist_history.json"

_KEYWORD_SYSTEM = """\
You are a job search strategist generating keyword clusters for an automated job board scraper.
The scraper queries the Adzuna AU API (aggregates SEEK + Indeed + more) with each keyword string.

GOAL: Maximum recall of relevant AI/ML opportunities in Sydney that the candidate can work in.
Think broadly — the filter and scoring stages handle precision; your job is coverage.
A missed opportunity is worse than a false positive.

You receive:
- Candidate profile (target roles, skills, visa)
- Current date and season context (intern cycle, grad season, term dates)
- Sample of job titles currently live on Australian job boards (market pulse)
- Historical performance: which clusters found shortlisted jobs vs generated noise
- Static clusters already configured (complement these, don't duplicate)

Factors to reason about when choosing keywords:
- Job type diversity: not only "intern" — include graduate, casual, part-time, contractor, associate
- Company size diversity: include startup, SME, and scale-up keywords alongside big-company terms
- Skill-based clusters: e.g. "PyTorch engineer Sydney", "recommender systems engineer" may surface niche roles
- Role-adjacent clusters: product AI, AI ops, data science may catch roles that suit the profile
- Seasonal opportunism: if it's Sep-Nov, lean into intern/grad program language
- What's trending in the market snapshot — if a role type keeps appearing, it's worth a cluster
- Negative learning: if a cluster consistently produces noise, drop or modify it

Output a JSON array of 8-12 search objects. Each:
  "keywords": search query string (2-6 words, natural language, no quotes needed)
  "job_type": "internship" | "parttime" | "contract" | "casual" | "" (empty = all types)
  "reason": one sentence why this cluster covers useful ground right now

Reply with a JSON array only — no prose, no markdown fences.\
"""


def _season_note(today: date) -> str:
    m = today.month
    if m in (9, 10, 11):
        return (
            "September–November: prime summer internship application season. "
            "Major companies open Dec–Feb intern programs now. "
            "Emphasise 'intern', 'graduate program', 'summer 2026' keywords."
        )
    if m in (12, 1, 2):
        return (
            "December–February: UNSW summer break — full-time intern programs running. "
            "No hour cap applies. Also target ongoing part-time and contractor roles starting soon."
        )
    if m in (3, 4):
        return (
            "March–April: UNSW Term 1 in session. 48hrs/fortnight cap applies. "
            "Focus on part-time, casual, and remote contractor clusters. "
            "Some winter intern programs (July start) begin opening applications."
        )
    if m in (5, 6):
        return (
            "May–June: approaching mid-year break. Winter intern programs (June–July start) opening. "
            "Part-time and contractor clusters still primary for now."
        )
    if m in (7, 8):
        return (
            "July–August: UNSW mid-year break. Short-term winter internships may be running. "
            "Approaching summer intern season — some companies open applications early (August). "
            "Good time to cast a wide net across all job types."
        )
    return ""


def _load_json(path: Path, default):
    if path.exists():
        try:
            with open(path) as f:
                return json.load(f)
        except Exception:
            pass
    return default


def _market_sample(config: dict) -> list:
    """Run 2 broad Adzuna searches to snapshot what's live right now."""
    app_id = os.environ.get("ADZUNA_APP_ID")
    app_key = os.environ.get("ADZUNA_APP_KEY")
    if not app_id or not app_key:
        return []
    titles = []
    for keywords in ["AI engineer Sydney", "machine learning Sydney"]:
        try:
            resp = requests.get(
                "https://api.adzuna.com/v1/api/jobs/au/search/1",
                params={
                    "app_id": app_id, "app_key": app_key,
                    "what": keywords, "where": "Sydney",
                    "results_per_page": 20, "sort_by": "date",
                    "content-type": "application/json",
                },
                timeout=15,
            )
            resp.raise_for_status()
            for item in resp.json().get("results", []):
                t = item.get("title", "").strip()
                c = item.get("company", {}).get("display_name", "").strip()
                if t:
                    titles.append(f"{t} @ {c}" if c else t)
        except Exception as e:
            log.warning(f"Market sample failed [{keywords}]: {e}")
    return titles[:40]


def generate(config: dict, state: dict, client) -> list:
    """
    Generate fresh keyword clusters with Sonnet.
    Writes generated_keywords.json and returns the searches list.
    On failure returns [] (orchestrator falls back to static searches).
    """
    today = date.today()
    profile = config.get("profile", {})
    static_keywords = [s["keywords"] for s in config.get("searches", []) if s.get("enabled")]
    history = _load_json(HISTORY_FILE, [])
    perf = _load_json(PERFORMANCE_FILE, {}).get("clusters", {})

    log.info("Keyword generator: scanning live market...")
    market = _market_sample(config)

    good = [
        f'"{k}" → {v["shortlisted"]} shortlisted from {v["total_found"]} found'
        for k, v in perf.items() if v.get("shortlisted", 0) > 0
    ]
    noise = [
        f'"{k}" → 0 shortlisted from {v["total_found"]} found'
        for k, v in perf.items()
        if v.get("shortlisted", 0) == 0 and v.get("total_found", 0) > 4
    ]
    recent_hits = [
        f"{j['company']} — {j['title']} (score {j['score']}/10, found via \"{j.get('keyword_cluster','')}\")"
        for j in history[-20:]
    ]

    user_msg = f"""CANDIDATE PROFILE
Target roles: {", ".join(profile.get("target_roles", []))}
Core skills: {", ".join(profile.get("core_skills", []))}
Not targeting: {", ".join(profile.get("not_target", []))}
Visa: {profile.get("visa", "")}
Degree: {profile.get("degree", "")}

CURRENT DATE: {today.isoformat()}
SEASON CONTEXT: {_season_note(today)}

LIVE MARKET SNAPSHOT (titles on Adzuna AU right now):
{chr(10).join(f"  - {t}" for t in market) if market else "  - (unavailable)"}

SEARCH PERFORMANCE HISTORY
High-signal clusters (produced shortlisted jobs):
{chr(10).join(f"  - {c}" for c in good) if good else "  - (no history yet)"}
Low-signal clusters (noise / no shortlisted jobs):
{chr(10).join(f"  - {c}" for c in noise) if noise else "  - (no history yet)"}

RECENT SHORTLISTED JOBS:
{chr(10).join(f"  - {j}" for j in recent_hits) if recent_hits else "  - (none yet)"}

STATIC CLUSTERS ALREADY CONFIGURED (complement these, don't duplicate):
{chr(10).join(f"  - {k}" for k in static_keywords)}

Generate 8-12 diverse keyword clusters."""

    try:
        resp = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=1024,
            system=_KEYWORD_SYSTEM,
            messages=[{"role": "user", "content": user_msg}],
        )
        raw = resp.content[0].text.strip()
        raw = re.sub(r"^```[a-z]*\n?", "", raw).rstrip("`").strip()
        searches = json.loads(raw)
        for s in searches:
            s["source"] = "generated"

        refresh_days = config.get("keyword_refresh_days", 7)
        payload = {
            "generated_at": str(today),
            "expires_at": str(today + timedelta(days=refresh_days)),
            "market_snapshot": market[:20],
            "searches": searches,
        }
        STATE_DIR.mkdir(exist_ok=True)
        with open(GENERATED_FILE, "w") as f:
            json.dump(payload, f, indent=2)

        log.info(f"Keyword generator: {len(searches)} clusters written to generated_keywords.json")
        return searches

    except Exception as e:
        log.warning(f"Keyword generation failed: {e} — orchestrator will use static searches only.")
        return []


def load_valid() -> list:
    """Return generated keywords if not yet expired, else []."""
    data = _load_json(GENERATED_FILE, None)
    if not data:
        return []
    expires = data.get("expires_at", "")
    if expires and date.fromisoformat(expires) < date.today():
        log.info("Generated keywords expired — refresh due.")
        return []
    searches = data.get("searches", [])
    log.info(f"Loaded {len(searches)} generated keyword clusters (valid until {expires}).")
    return searches


def refresh_due(state: dict, config: dict) -> bool:
    """True if it's time to regenerate keywords."""
    refresh_days = config.get("keyword_refresh_days", 7)
    last = state.get("last_keyword_refresh")
    if not last:
        return True
    return (date.today() - date.fromisoformat(last)).days >= refresh_days


# ── Performance tracking ──────────────────────────────────────────────────────

def update_performance(keyword: str, found: int, passed: int, shortlisted: int) -> None:
    """Record how many jobs a keyword cluster found / passed filter / got shortlisted."""
    perf = _load_json(PERFORMANCE_FILE, {"clusters": {}})
    entry = perf["clusters"].setdefault(keyword, {
        "runs": 0, "total_found": 0, "passed_filter": 0, "shortlisted": 0,
    })
    entry["runs"] += 1
    entry["total_found"] += found
    entry["passed_filter"] += passed
    entry["shortlisted"] += shortlisted
    entry["last_run"] = str(date.today())
    STATE_DIR.mkdir(exist_ok=True)
    with open(PERFORMANCE_FILE, "w") as f:
        json.dump(perf, f, indent=2)


def record_shortlist(shortlisted_jobs: list, keyword_map: dict) -> None:
    """Append shortlisted jobs to history so future keyword generation can learn from them."""
    history = _load_json(HISTORY_FILE, [])
    for job in shortlisted_jobs:
        history.append({
            "company": job.get("company", ""),
            "title": job.get("title", ""),
            "score": job.get("score", 0),
            "source": job.get("source", ""),
            "keyword_cluster": keyword_map.get(job.get("id", ""), ""),
            "date": str(date.today()),
        })
    history = history[-100:]  # keep last 100 shortlisted jobs
    STATE_DIR.mkdir(exist_ok=True)
    with open(HISTORY_FILE, "w") as f:
        json.dump(history, f, indent=2)
