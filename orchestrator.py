"""
orchestrator.py — AI Job Search Loop entry point.

TWO MODES:

  OVERNIGHT (default) — full pipeline, bills Anthropic API, sends email:
    python3 orchestrator.py

  LIVE SESSION — scouts only, zero API calls, saves live_jobs.json for
    Claude to screen interactively in this Claude Code session (Pro plan):
    python3 orchestrator.py --live

Overnight pipeline:
  1. Load config + local state
  2. Keyword refresh (Sonnet, every 7 days)
  3. Scout: Adzuna + GradConnection + JobSpy + Exa
  4. Deduplicate against seen job IDs
  5. Screener Phase 1: Haiku hard-filters ineligible jobs
  5b. Firecrawl enrichment (thin JD summaries)
  5c. Screener Phase 2: Haiku/Sonnet scores remaining jobs 1-10
  6. Persist new IDs to local state
  7. Company briefs via Exa (Phase C)
  8. Notifier: email shortlist via Gmail SMTP

Live mode exits after step 4 — no Anthropic API calls, no email.

Required env vars (overnight only):
  ANTHROPIC_API_KEY     — get at console.anthropic.com
  GMAIL_APP_PASSWORD    — Gmail 2FA app password for SMTP sending

Optional env vars (both modes):
  EXA_API_KEY           — for Exa startup source + company briefs
  FIRECRAWL_API_KEY     — for JD enrichment
  LOG_LEVEL             — DEBUG | INFO (default) | WARNING
"""
import argparse
import json
import logging
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).parent


def _load_dotenv():
    """Load .env file from the loop directory into os.environ (no extra packages needed)."""
    env_file = BASE_DIR / ".env"
    if not env_file.exists():
        return
    with open(env_file) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            os.environ.setdefault(key.strip(), val.strip())


_load_dotenv()

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("orchestrator")


def _check_prereqs(live: bool = False) -> bool:
    ok = True
    if not live and not os.environ.get("ANTHROPIC_API_KEY"):
        log.error("Missing ANTHROPIC_API_KEY — get one at console.anthropic.com")
        ok = False
    if not live and not os.environ.get("GMAIL_APP_PASSWORD"):
        log.warning("Missing GMAIL_APP_PASSWORD — loop will run but email won't send")
    return ok


def _load_config() -> dict:
    cfg_path = BASE_DIR / "config.json"
    with open(cfg_path) as f:
        return json.load(f)


def run(live: bool = False):
    if not _check_prereqs(live=live):
        sys.exit(1)

    import state as state_mod
    import scout
    import screener
    import notifier
    import keyword_generator as kw_gen

    client = None
    if not live:
        import anthropic
        client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from env
    config = _load_config()

    # ── 1. State ──────────────────────────────────────────────────────────────
    state = state_mod.load()
    seen_ids: set = set(state.get("seen_ids", []))
    log.info(f"State: {len(seen_ids)} jobs already seen.")

    # ── 2. Keyword refresh (skipped in live mode — no API calls) ─────────────
    generated_searches = []
    if not live and kw_gen.refresh_due(state, config):
        log.info("Keyword refresh due — generating new search clusters with Sonnet...")
        generated_searches = kw_gen.generate(config, state, client)
        state = state_mod.mark_keyword_refresh(state)
    else:
        generated_searches = kw_gen.load_valid()

    # ── 3. Scout ──────────────────────────────────────────────────────────────
    raw_jobs, keyword_map = scout.run_searches(config, extra_searches=generated_searches)

    # ── 3b. Manual inbox ──────────────────────────────────────────────────────
    inbox_file = BASE_DIR / "manual_inbox.json"
    if inbox_file.exists():
        with open(inbox_file) as f:
            inbox = json.load(f)
        manual_jobs = inbox.get("pending", [])
        if manual_jobs:
            log.info(f"Manual inbox: {len(manual_jobs)} job(s) queued.")
            raw_jobs.extend(manual_jobs)
            with open(inbox_file, "w") as f:
                json.dump({"pending": []}, f, indent=2)

    # ── 4. Deduplicate ────────────────────────────────────────────────────────
    new_jobs = [j for j in raw_jobs if j["id"] not in seen_ids]
    log.info(f"Dedup: {len(raw_jobs)} raw → {len(new_jobs)} new.")

    if not new_jobs:
        log.info("Nothing new — updating state and exiting.")
        state_mod.save(state_mod.mark_seen(state, [j["id"] for j in raw_jobs]))
        return

    # ── LIVE MODE: save for interactive Claude screening, then exit ───────────
    if live:
        live_file = BASE_DIR / "live_jobs.json"
        with open(live_file, "w") as f:
            json.dump(new_jobs, f, indent=2, ensure_ascii=False)
        state_mod.save(state_mod.mark_seen(state, [j["id"] for j in new_jobs]))

        by_source: dict = {}
        for j in new_jobs:
            src = j.get("source", "unknown")
            by_source[src] = by_source.get(src, 0) + 1

        print(f"\n{'='*55}")
        print(f"LIVE MODE — {len(new_jobs)} new jobs found")
        for src, count in sorted(by_source.items(), key=lambda x: -x[1]):
            print(f"  {src:30s} {count}")
        print(f"\nSaved → loop/live_jobs.json")
        print(f"{'='*55}")
        print('\nIn Claude Code: "screen live_jobs.json"')
        return

    # ── 5, 5b & 6. Screen ─────────────────────────────────────────────────────
    passed = screener.filter_jobs(new_jobs, config, client)
    firecrawl_key = os.environ.get("FIRECRAWL_API_KEY", "")
    passed = screener.enrich_jobs(passed, firecrawl_key)
    shortlist = screener.score_jobs(passed, config, client)

    # ── 7. Persist state ──────────────────────────────────────────────────────
    state_mod.save(state_mod.mark_seen(state, [j["id"] for j in new_jobs]))
    log.info(f"State saved: {len(new_jobs)} new IDs recorded.")

    # ── 7b. Update search performance + shortlist history ─────────────────────
    # Build per-keyword counts for performance tracking
    passed_ids = {j["id"] for j in passed}
    shortlist_ids = {j["id"] for j in shortlist}
    kw_counts: dict = {}
    for job in new_jobs:
        kw = keyword_map.get(job["id"], "")
        if not kw:
            continue
        entry = kw_counts.setdefault(kw, {"found": 0, "passed": 0, "shortlisted": 0})
        entry["found"] += 1
        if job["id"] in passed_ids:
            entry["passed"] += 1
        if job["id"] in shortlist_ids:
            entry["shortlisted"] += 1
    for kw, counts in kw_counts.items():
        kw_gen.update_performance(kw, counts["found"], counts["passed"], counts["shortlisted"])

    if shortlist:
        kw_gen.record_shortlist(shortlist, keyword_map)

    # ── 7c. Company briefs (Phase C) ──────────────────────────────────────────
    exa_key = os.environ.get("EXA_API_KEY", "")
    if shortlist and exa_key:
        log.info(f"Phase C: enriching company briefs for {len(shortlist)} shortlisted job(s)...")
        shortlist = screener.enrich_company_briefs(shortlist, exa_key)

    # ── 7d. Executive summary ─────────────────────────────────────────────────
    briefing = screener.summarise_shortlist(shortlist, client) if shortlist else ""

    # ── 8. Prepare applications (optional — controlled by config.auto_prepare) ─
    # Resume tailoring and cover-letter drafting live in a private companion module
    # (they hold personal resume content), so the public pipeline stops at the shortlist.

    # ── 9. Notify ─────────────────────────────────────────────────────────────
    if shortlist:
        notifier.send_shortlist(shortlist, config, briefing=briefing)
    else:
        log.info("Shortlist empty — no email sent.")

    log.info(f"Done. {len(shortlist)} job(s) in shortlist.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AI Job Search Loop")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Live session mode: scouts only, no API calls, outputs live_jobs.json for Claude to screen interactively",
    )
    args = parser.parse_args()
    run(live=args.live)
