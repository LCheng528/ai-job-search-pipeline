# AI Job Search Pipeline

A Python pipeline that collects Australian job ads from several sources, removes duplicates, uses a small LLM to drop roles that fail hard eligibility rules, and uses a stronger LLM to score the rest against a candidate profile. The shortlist arrives by email.

Searching and filtering by hand took about an hour per session, and most of that time went on ads I could not apply for. This pipeline does that first pass.

## Results

Measured from the pipeline's own logs, 22 August to 14 November 2026:

| | |
|---|---|
| Unique listings screened | 705 |
| Shortlisted (score above 6 of 10) | 19 |
| My applications that came from the shortlist | 7 of 14 |
| Total API cost | about AUD 15 |

## How it works

```mermaid
flowchart LR
    A[Collect<br/>Adzuna, GradConnection,<br/>LinkedIn, Exa] --> B[Deduplicate<br/>hashed IDs]
    M[Manual inbox] --> B
    B --> C[Filter<br/>small model,<br/>hard rules]
    C --> D[Score 1 to 10<br/>stronger model]
    D --> E[Email shortlist]
    D -. results per keyword .-> K[Keyword engine]
    K -. weekly new terms .-> A
```

| Stage | File | What it does |
|---|---|---|
| Collect | `job_pipeline/scout.py` | Queries each enabled source and maps every ad to one schema. Drops category pages and ads with no company. |
| Deduplicate | `job_pipeline/orchestrator.py`, `job_pipeline/state.py` | Gives each ad a stable ID from a hash of source and URL, and drops anything seen before any paid API call. |
| Filter | `job_pipeline/screener.py` | Sends ads in batches of 10 to a small model that returns PASS or DROP against rules in `config.json` (for example PhD only, wrong location, ongoing full-time). |
| Score | `job_pipeline/screener.py` | Sends survivors in batches of 8 to a stronger model that returns a score, a reason and an eligibility flag as JSON. |
| Notify | `job_pipeline/notifier.py` | Adds a short company brief to each shortlisted role and emails the list. |
| Learn | `job_pipeline/keyword_generator.py` | Records found, passed and shortlisted counts for each of 54 search keyword clusters and refreshes the search terms weekly, favouring the ones that produce shortlisted roles. |

Sources, searches, filters, profile and models all live in `config.json`, so changing targets never means changing code.

## Project structure

```
ai-job-search-pipeline/
├── job_pipeline/
│   ├── __main__.py            entry point for python -m job_pipeline
│   ├── orchestrator.py        runs the stages in order
│   ├── scout.py               collects ads from each source
│   ├── screener.py            LLM filter and scoring
│   ├── notifier.py            shortlist email
│   ├── keyword_generator.py   weekly search term refresh
│   ├── state.py               seen-ad IDs
│   └── add_job.py             adds a manually found ad
├── tests/
│   └── test_pipeline.py
├── .github/workflows/tests.yml   runs the tests on every push
├── config.example.json
├── manual_inbox.example.json
├── .env.example
└── requirements.txt
```

## Design decisions

- **Model routing.** Most ads fail a hard rule, so the cheap model does the bulk filtering and the stronger model only sees the survivors.
- **Deduplication before any paid call.** No ad is screened or paid for twice.
- **Batching.** One request covers 8 to 10 ads instead of one request per ad.
- **No-cost live mode.** `--live` collects and deduplicates only, then saves the ads to a file for screening in an interactive session. Paid calls are reserved for scheduled runs.
- **Flat JSON output.** Nested fields from the model proved unreliable, so every returned field is a plain string or number.

## Known issue

In September 2026 the API credit ran out during scheduled runs. The filter failed open, so 294 ads were marked as seen without being screened, and nothing raised an alert. The planned fix is to stop on billing or authentication errors, send an alert email, and mark an ad as seen only after it has been screened.

## Run it

Python 3.10 or later.

```bash
pip install -r requirements.txt
cp config.example.json config.json            # profile, searches and filters
cp .env.example .env                          # API keys
cp manual_inbox.example.json manual_inbox.json

python -m job_pipeline --live    # collect and deduplicate only, no LLM calls
python -m job_pipeline           # full run: filter, score, email
python -m pytest -q              # tests for IDs, filters, parsing and state
```

To add an ad found elsewhere, such as a newsletter or referral, to the next run:

```bash
python -m job_pipeline.add_job --company "Example" --role "AI Intern" --url "https://..." --type internship
```

## Stack

Python, Anthropic API (Claude Haiku and Sonnet), Adzuna API, JobSpy, BeautifulSoup, Exa, Firecrawl, Gmail SMTP, Windows Task Scheduler with WSL, Claude Code

## Limits

- Precision is not measured. Shortlists were judged by hand and there is no labelled test set.
- Scraped sources depend on each site's layout and terms of use.
- My private version also tailors resumes and drafts cover letters. Those modules contain personal resume content and are not included here.
