# AI Job Search Pipeline

A Python pipeline that pulls Australian job listings from several sources, removes duplicates, uses a small LLM to drop roles I'm not eligible for, and uses a stronger LLM to score the rest against my profile, then emails me a shortlist.

I built it because job hunting as an international student means wading through hundreds of listings that say "citizens or PR only". Doing that first pass by hand took about an hour per search session.

**Results (22 Aug – 14 Nov 2026):** 705 unique listings screened → 19 shortlisted → 7 of my 14 applications in that period came from this pipeline. Total API spend: about AUD 15.

## How it works

```mermaid
flowchart LR
    A[Scout<br/>Adzuna API · GradConnection · LinkedIn via JobSpy · Exa] --> B[Deduplicate<br/>hashed IDs vs. seen list]
    M[Manual inbox<br/>add_job.py] --> B
    B --> C[Filter<br/>Claude Haiku<br/>hard eligibility rules]
    C --> D[Score 1–10<br/>Claude Sonnet<br/>fit vs. profile]
    D --> E[Company briefs<br/>Exa]
    E --> F[Email shortlist<br/>Gmail SMTP]
    D -. results per keyword .-> K[Keyword engine<br/>weekly refresh]
    K -. new search terms .-> A
```

| Step | File | What it does |
|---|---|---|
| 1. Scout | `scout.py` | Queries each enabled source and normalises every listing to one schema. Skips category pages and listings with no company. |
| 2. Deduplicate | `orchestrator.py`, `state.py` | Each listing gets a stable ID (hash of source + URL). Anything already seen is dropped **before** any paid API call. |
| 3. Filter | `screener.py` | Claude Haiku classifies jobs PASS/DROP in batches of 10 against hard rules from `config.json` (citizenship/PR only, PhD only, wrong location, full-time ongoing). |
| 4. Score | `screener.py` | Claude Sonnet scores the survivors 1–10 in batches of 8 and returns structured JSON: score, why it fits, a work-rights flag. |
| 5. Brief + notify | `screener.py`, `notifier.py` | Adds a short company brief for each shortlisted role and emails the list. |
| Feedback loop | `keyword_generator.py` | Tracks found / passed / shortlisted per search keyword (54 clusters so far) and asks the LLM for new terms once a week, steering searches toward keywords that produce shortlisted roles. |

Everything that changes between runs (sources, searches, filters, profile, models) lives in `config.json`, so changing targets never means touching code.

## Design decisions

- **Cheap model for bulk work, strong model only where judgement matters.** Most listings fail a hard rule, so Haiku handles the filter. Sonnet only sees what passes.
- **Dedup before every paid call.** A listing is never screened or paid for twice.
- **Batching.** 8–10 jobs per request instead of one call per job.
- **Zero-API live mode.** `python3 orchestrator.py --live` scouts and deduplicates only, then saves `live_jobs.json` so screening can be done interactively on a flat-rate plan. Paid API calls are kept to unattended scheduled runs.
- **Flat JSON from the model.** Nested output fields proved unreliable, so every field the model returns is a plain string or integer.

## What went wrong (and the fix)

In September 2026 the API credit ran out mid-run. The filter **failed open**: listings were marked as seen without being screened, and nothing alerted me for weeks. 294 listings were lost that way.

The lesson: fail closed on billing or auth errors, send an alert email, and only mark a job as seen once it has actually been screened. That fix is next on the list.

## Run it

Requires Python 3.10+.

```bash
pip install -r requirements.txt
cp config.example.json config.json            # set your profile, searches and filters
cp .env.example .env                          # add your API keys
cp manual_inbox.example.json manual_inbox.json

python3 orchestrator.py --live   # scout + dedup only, no LLM calls
python3 orchestrator.py          # full run: filter, score, email
python3 test_pipeline.py         # tests for the deterministic parts (IDs, filters, parsing, state)
```

Add a job you found elsewhere (newsletter, referral) to the next run:

```bash
python3 add_job.py --company "Example" --role "AI Intern" --url "https://..." --type internship
```

## Stack

Python · Anthropic API (Claude Haiku, Claude Sonnet) · Adzuna API · JobSpy · BeautifulSoup · Exa · Firecrawl · Gmail SMTP · Windows Task Scheduler + WSL for scheduled runs

## Limits

- No measured precision: shortlists were judged by hand and there is no labelled test set.
- Scraping-based sources depend on each site's terms of use and page layout.
- My private copy also tailors resumes at the Word XML level and drafts cover letters. Those modules hold personal resume content, so they are not included here.

## How it was built

I designed the pipeline, set every rule, target and cost limit, wrote the configuration and reviewed each change. The Python was written with Claude Code, and problems were debugged together.
