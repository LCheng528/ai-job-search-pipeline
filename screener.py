"""
screener.py — two-phase AI screening using the Anthropic API.

Phase 1 (filter): Claude Haiku classifies each job PASS/DROP against hard rules.
  Batched 10 at a time — cheap and fast.

Phase 2 (score): Claude Haiku scores each PASS job 1–10 against the candidate profile in config.json.
  Returns score, why_fits, visa_status, angle for each shortlisted job.

Model routing is read from config.screener:
  model_for_bulk_filter  → Haiku (default)
  model_for_scoring      → Haiku or Sonnet (configurable)
"""
import json
import logging
import re

import anthropic

log = logging.getLogger(__name__)

# ── System prompts (static — eligible for prompt caching) ────────────────────

_FILTER_SYSTEM = """\
You are a strict job eligibility classifier. Classify each job as PASS or DROP.
DROP if ANY rule below is violated. PASS otherwise.
Reply with a JSON array only — no prose, no markdown fences.

Rules:
{block_rules}
- Job explicitly requires a PhD or doctoral degree. Roles marked "(PhD)" in the title are PhD-only — DROP. Roles marked "(BS/MS)" are fine — PASS.
- Job is a formal Honours program or requires an Honours degree.

Output schema (one object per input job):
[{{"id": "<id>", "decision": "PASS" | "DROP", "reason": "<one phrase>"}}]\
"""

_SCORE_SYSTEM = """\
You are a career advisor scoring jobs for one candidate.
Candidate: {degree}
Work rights: {visa}
Target roles: {target_roles}.
Core skills: {core_skills}.
NOT targeting: {not_target}.

IMPORTANT scoring rules:
- Score ≤ 4 for gig/contractor platform work (Alignerr, Outlier, Scale AI, Remotasks, Surge AI, DataAnnotation, etc.) — these do not count as skilled employment for PR pathways and offer no career development.
- Score ≤ 4 for any role that is clearly freelance/gig with no employer relationship.
- Prefer internship and genuine part-time employment at real companies. Score these higher.
- AI-first (8 Dec 2026): any AI-related role is top tier, including AI combined with another field. Score AI + property/real estate or AI + e-commerce/retail roles higher: the candidate has real work in both.
- Plain software engineering, data analyst or general IT roles with no AI focus are second tier: score them at most 6.
- Score ≤ 6 means not worth the candidate's time.
Reply with a JSON array only — no prose, no markdown fences.

For skills_order: rank these five keywords by relevance to this role, comma-separated: AI, Programming, Software, Tools, Languages.
For projects_first: write "recommender" for ML/AI/data roles, "quiz" for SWE/backend/platform roles.

Output schema (one object per input job, all values are strings or integers):
[{{
  "id": "<id>",
  "score": <int 1-10>,
  "why_fits": "<one sentence>",
  "visa_status": "CLEAR or CHECK",
  "visa_note": "<one sentence explaining visa status>",
  "angle": "<one of: AI/ML, SWE, data analyst, tech support, commerce/ops>",
  "skills_order": "<comma-separated order e.g. AI,Programming,Software,Tools,Languages>",
  "projects_first": "<recommender or quiz>"
}}]\
"""

_SUMMARY_SYSTEM = """\
Write a 2-3 sentence briefing for the candidate about their job shortlist this run.
Name the standout role first. Flag any important caveats (visa CHECK, seniority mismatch, deadline urgency).
Be direct — write like a smart recruiter friend texting them, not a formal report.\
"""


# ── Helpers ───────────────────────────────────────────────────────────────────

def _build_block_rules(filters: dict) -> str:
    lines = []
    for kw in filters.get("block_keywords", []):
        lines.append(f"- Description or title contains: \"{kw}\"")
    for co in filters.get("block_companies", []):
        lines.append(f"- Company name is: \"{co}\"")
    if filters.get("block_fulltime_ongoing"):
        lines.append("- Job is clearly full-time permanent/ongoing (internship, part-time, contract, casual are all fine)")
    if filters.get("require_sydney_or_remote"):
        lines.append("- Location is not in Sydney NSW and is not remote or hybrid")
    return "\n".join(lines)


def _batch(items: list, n: int):
    for i in range(0, len(items), n):
        yield items[i:i + n]


def _parse_json_array(text: str) -> list:
    m = re.search(r"\[.*?\]", text, re.DOTALL)
    if m:
        return json.loads(m.group())
    return json.loads(text.strip())


def _slim(job: dict, keys: list) -> dict:
    return {k: job[k] for k in keys if k in job}


# ── Phase 1: Hard filter ──────────────────────────────────────────────────────

def filter_jobs(jobs: list, config: dict, client: anthropic.Anthropic) -> list:
    """Drop jobs that violate hard eligibility rules. Returns PASS jobs only."""
    if not jobs:
        return []

    filters = config.get("filters", {})
    model = config.get("screener", {}).get("model_for_bulk_filter", "claude-haiku-4-5-20251001")
    system = _FILTER_SYSTEM.format(block_rules=_build_block_rules(filters))
    passed = []

    for chunk in _batch(jobs, 10):
        payload = json.dumps(
            [_slim(j, ["id", "title", "company", "type", "location", "summary"]) for j in chunk],
            indent=2,
        )
        try:
            resp = client.messages.create(
                model=model,
                max_tokens=1024,
                system=system,
                messages=[{"role": "user", "content": f"Classify:\n{payload}"}],
            )
            results = {r["id"]: r for r in _parse_json_array(resp.content[0].text)}
            for j in chunk:
                verdict = results.get(j["id"], {})
                if verdict.get("decision") == "PASS":
                    passed.append(j)
                else:
                    log.info(f"  DROP: {j['company']} — {j['title']}  ({verdict.get('reason', '')})")
        except Exception as e:
            log.warning(f"Filter batch error: {e} — passing chunk through as-is")
            passed.extend(chunk)

    log.info(f"Filter: {len(passed)}/{len(jobs)} jobs passed.")
    return passed


# ── Phase 2: Score ────────────────────────────────────────────────────────────

def score_jobs(jobs: list, config: dict, client: anthropic.Anthropic) -> list:
    """Score jobs 1–10. Returns only those above min_relevance_score."""
    if not jobs:
        return []

    profile = config.get("profile", {})
    filters = config.get("filters", {})
    min_score = filters.get("min_relevance_score", 6)
    model = config.get("screener", {}).get("model_for_scoring", "claude-haiku-4-5-20251001")

    system = _SCORE_SYSTEM.format(
        degree=profile.get("degree", ""),
        visa=profile.get("visa", ""),
        target_roles=", ".join(profile.get("target_roles", [])),
        core_skills=", ".join(profile.get("core_skills", [])),
        not_target=", ".join(profile.get("not_target", [])),
    )

    scores: dict = {}
    for chunk in _batch(jobs, 8):
        payload = json.dumps(
            [_slim(j, ["id", "title", "company", "type", "location", "summary"]) for j in chunk],
            indent=2,
        )
        try:
            resp = client.messages.create(
                model=model,
                max_tokens=4096,
                system=system,
                messages=[{"role": "user", "content": f"Score for the candidate:\n{payload}"}],
            )
            for r in _parse_json_array(resp.content[0].text):
                scores[r["id"]] = r
        except Exception as e:
            log.warning(f"Scoring batch failed: {e} — skipping chunk")

    shortlist = []
    for j in jobs:
        s = scores.get(j["id"], {})
        sc = s.get("score", 0)
        if sc > min_score:
            shortlist.append({**j, **s})
            log.info(f"  SHORTLIST {sc}/10: {j['company']} — {j['title']}")
        else:
            log.info(f"  score {sc}/10 (below {min_score}): {j['company']} — {j['title']}")

    log.info(f"Scoring: {len(shortlist)} jobs shortlisted.")
    return shortlist


# ── Executive summary ─────────────────────────────────────────────────────────

def enrich_jobs(jobs: list, api_key: str, max_fetches: int = 30) -> list:
    """Fetch full JD text via Firecrawl for jobs with thin summaries.
    Only enriches Adzuna/GradConnection results (< 150 char summaries).
    Skips JobSpy/Exa results which already have rich descriptions.
    Caps at max_fetches per run to stay within free tier (500 credits/month).
    Requires: pip install firecrawl-py. Set FIRECRAWL_API_KEY env var.
    """
    if not api_key:
        return jobs
    try:
        from firecrawl import FirecrawlApp
    except ImportError:
        log.warning("firecrawl-py not installed — skipping enrichment. Run: pip install firecrawl-py")
        return jobs

    app = FirecrawlApp(api_key=api_key)
    enriched = list(jobs)
    fetches = 0

    for i, job in enumerate(enriched):
        if fetches >= max_fetches:
            log.info(f"Firecrawl: hit cap of {max_fetches} fetches — remaining jobs scored on short summary.")
            break
        source = job.get("source", "")
        summary = job.get("summary", "")
        url = job.get("url", "")
        # Skip already-rich sources, jobs with no URL, and SEEK (JS + anti-bot blocks Firecrawl)
        if source in ("jobspy_linkedin", "exa_seek") or not url or len(summary) >= 150:
            continue
        if "seek.com.au" in url:
            continue
        try:
            result = app.scrape_url(url, formats=["markdown"])
            text = (result.markdown or "")[:1200].strip()
            if text:
                enriched[i] = {**job, "summary": text}
                fetches += 1
                log.info(f"Firecrawl enriched: {job.get('company')} — {job.get('title')} ({len(text)} chars)")
        except Exception as e:
            log.debug(f"Firecrawl fetch failed [{url[:60]}]: {e}")

    if fetches:
        log.info(f"Firecrawl: enriched {fetches} jobs with full JD text.")
    return enriched


def enrich_company_briefs(shortlist: list, exa_key: str) -> list:
    """Add a 2-3 sentence company brief to each shortlisted job via Exa search.
    Covers: company size, funding stage, product mission, visa/sponsorship signals.
    Skips jobs that already have a brief or where Exa returns nothing useful.
    """
    if not exa_key or not shortlist:
        return shortlist

    try:
        from exa_py import Exa
    except ImportError:
        log.warning("exa-py not installed — skipping company briefs. Run: pip install exa-py")
        return shortlist

    exa = Exa(api_key=exa_key)
    enriched = list(shortlist)

    for i, job in enumerate(enriched):
        if job.get("company_brief"):
            continue
        company = job.get("company", "").strip()
        if not company or company.lower() in ("", "unknown", "[company tbd]"):
            continue
        try:
            results = exa.search(
                f"{company} company employees funding stage product",
                num_results=3,
                contents={"highlights": {"numSentences": 2, "highlightsPerUrl": 2}},
            )
            snippets = []
            for r in results.results:
                for h in (r.highlights or []):
                    clean_lines = []
                    for line in h.split("\n"):
                        line = line.strip()
                        if not line or line == "..." or line.startswith(("#", "[", "*", "- ", "PIPE", "IPO")):
                            continue
                        if len(line) < 45 or "Crunchbase" in line or "FundingAmount" in line:
                            continue
                        clean_lines.append(line)
                    text = " ".join(clean_lines[:2])
                    if len(text) >= 60:
                        snippets.append(text)
            if not snippets:
                continue
            brief = " ".join(snippets[:2])[:500]
            enriched[i] = {**job, "company_brief": brief}
            log.info(f"Company brief added: {company}")
        except Exception as e:
            log.debug(f"Company brief fetch failed [{company}]: {e}")

    return enriched


def summarise_shortlist(shortlist: list, client: anthropic.Anthropic) -> str:
    """Generate a 2-3 sentence briefing on the shortlist. Uses Haiku — cheap."""
    if not shortlist:
        return ""
    lines = [
        f"- {j['company']} — {j['title']} (score {j.get('score','?')}/10, visa {j.get('visa_status','?')}): {j.get('why_fits','')}"
        for j in shortlist
    ]
    try:
        resp = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=150,
            system=_SUMMARY_SYSTEM,
            messages=[{"role": "user", "content": "\n".join(lines)}],
        )
        return resp.content[0].text.strip()
    except Exception as e:
        log.warning(f"Summary generation failed: {e}")
        return ""
