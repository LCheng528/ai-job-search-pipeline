"""
scout.py — searches Australian job boards for AI roles in Sydney.

Sources:
  adzuna_au         — Adzuna AU API (aggregates SEEK + Indeed). Needs ADZUNA_APP_ID + ADZUNA_APP_KEY.
  gradconnection_au — GradConnection AU (IT internships + grad jobs). No key needed.
  jobspy_au         — LinkedIn direct scraping via python-jobspy. No API key. Needs: pip install python-jobspy && playwright install chromium
  serpapi_au        — Google Jobs via SerpAPI (real individual listings). Needs SERPAPI_API_KEY. Free: 100/month.

Job schema returned:
  id       — unique string
  title    — role title
  company  — company name
  location — location string
  type     — internship | part_time | contract | casual | full_time | graduate
  summary  — short description (plain text)
  url      — apply link
  source   — "adzuna" | "gradconnection" | "manual" | "jobspy_linkedin" | "serpapi"
"""
import hashlib
import logging
import os
import re

import requests
from bs4 import BeautifulSoup

log = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-AU,en;q=0.9",
}
_ADZUNA_BASE = "https://api.adzuna.com/v1/api/jobs/au/search/1"


def _make_id(prefix: str, key: str) -> str:
    return f"{prefix}_" + hashlib.md5(key.lower().encode()).hexdigest()[:10]


def _infer_type(text: str, hint: str) -> str:
    t = text.lower()
    if "intern" in t:
        return "internship"
    if "part time" in t or "part-time" in t:
        return "part_time"
    if "contract" in t or "contractor" in t:
        return "contract"
    if "casual" in t:
        return "casual"
    return hint or "full_time"


def _is_category_url(url: str) -> bool:
    """Return True if URL is a job board category/listing page rather than an individual job."""
    if not url:
        return True
    # SEEK individual job: seek.com.au/job/12345678
    # SEEK category page:  seek.com.au/ai-engineer-jobs/in-All-Sydney-NSW
    if "seek.com.au" in url and not re.search(r"/job/\d+", url):
        return True
    return False


def _is_valid_adzuna_job(job: dict) -> bool:
    """Return False for Adzuna entries that lack a company name or have a category-level URL."""
    if not job.get("company", "").strip():
        return False
    if _is_category_url(job.get("url", "")):
        return False
    return True


# ── Adzuna AU ─────────────────────────────────────────────────────────────────

def search_adzuna(keywords: str, job_type: str, max_results: int = 20) -> list:
    """Search Adzuna AU API (aggregates SEEK + Indeed + more)."""
    app_id = os.environ.get("ADZUNA_APP_ID")
    app_key = os.environ.get("ADZUNA_APP_KEY")
    if not app_id or not app_key:
        log.warning("ADZUNA_APP_ID / ADZUNA_APP_KEY not set — skipping Adzuna.")
        return []

    params = {
        "app_id": app_id,
        "app_key": app_key,
        "what": keywords,
        "where": "Sydney",
        "results_per_page": min(max_results, 50),
        "distance": 25,
        "sort_by": "date",
        "content-type": "application/json",
    }
    jobs = []
    try:
        resp = requests.get(_ADZUNA_BASE, params=params, timeout=15)
        resp.raise_for_status()
        for item in resp.json().get("results", []):
            title = item.get("title", "")
            company = item.get("company", {}).get("display_name", "")
            location = item.get("location", {}).get("display_name", "Sydney, NSW")
            url = item.get("redirect_url", "")
            desc = item.get("description", "")
            adzuna_id = str(item.get("id", ""))
            jobs.append({
                "id": f"adzuna_{adzuna_id}" if adzuna_id else _make_id("adzuna", url or title),
                "title": title,
                "company": company,
                "location": location,
                "type": _infer_type(title + " " + desc, job_type),
                "summary": desc[:400],
                "url": url,
                "source": "adzuna",
            })
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 401:
            log.error("Adzuna: invalid credentials — check ADZUNA_APP_ID / ADZUNA_APP_KEY")
        else:
            log.warning(f"Adzuna search failed [{keywords}]: {e}")
    except Exception as e:
        log.warning(f"Adzuna search failed [{keywords}]: {e}")
    return jobs


# ── GradConnection AU ─────────────────────────────────────────────────────────

_GRADCONNECTION_PAGES = [
    ("https://au.gradconnection.com/internships/information-technology/sydney/", "internship"),
    ("https://au.gradconnection.com/graduate-jobs/information-technology/sydney/", "graduate"),
]

def search_gradconnection(max_results: int = 40) -> list:
    """Scrape GradConnection AU IT internships + grad jobs in Sydney. No API key needed."""
    jobs = []
    seen_urls: set = set()

    for page_url, job_type in _GRADCONNECTION_PAGES:
        try:
            resp = requests.get(page_url, headers=_HEADERS, timeout=15)
            if resp.status_code != 200:
                log.warning(f"GradConnection {resp.status_code} for {page_url}")
                continue

            soup = BeautifulSoup(resp.text, "html.parser")
            # Job links follow the pattern /employers/<company>/jobs/<slug>/
            job_links = soup.find_all("a", href=re.compile(r"/employers/.+?/jobs/"))

            for a in job_links:
                href = a.get("href", "")
                job_url = f"https://au.gradconnection.com{href}" if href.startswith("/") else href
                if job_url in seen_urls:
                    continue
                seen_urls.add(job_url)

                title = a.get_text(strip=True)
                # Extract company name from URL slug: /employers/canva/jobs/... → "Canva"
                m = re.search(r"/employers/([^/]+)/jobs/", href)
                company = m.group(1).replace("-", " ").title() if m else ""

                jobs.append({
                    "id": _make_id("gc", job_url),
                    "title": title,
                    "company": company,
                    "location": "Sydney, NSW",
                    "type": job_type,
                    "summary": "",
                    "url": job_url,
                    "source": "gradconnection",
                })

                if len(jobs) >= max_results:
                    break

        except Exception as e:
            log.warning(f"GradConnection failed: {e}")

    log.info(f"GradConnection: {len(jobs)} listings found.")
    return jobs


# ── JobSpy (LinkedIn direct scraping) ────────────────────────────────────────

def search_jobspy(keywords: str, location: str = "Sydney, NSW, Australia", max_results: int = 20) -> list:
    """Scrape LinkedIn jobs directly via python-jobspy. No API key needed.
    Requires: pip install python-jobspy && playwright install chromium
    """
    try:
        from jobspy import scrape_jobs
    except ImportError:
        log.warning("python-jobspy not installed — skipping LinkedIn. Run: pip install python-jobspy")
        return []
    try:
        df = scrape_jobs(
            site_name=["linkedin"],
            search_term=keywords,
            location=location,
            results_wanted=max_results,
            hours_old=168,
            linkedin_fetch_description=True,
        )
        jobs = []
        for _, row in df.iterrows():
            url = str(row.get("job_url") or row.get("job_url_direct") or "")
            company = str(row.get("company") or "").strip()
            title = str(row.get("title") or "").strip()
            desc = str(row.get("description") or "")[:400]
            if not title:
                continue
            jobs.append({
                "id": _make_id("jobspy", url or title + company),
                "title": title,
                "company": company,
                "location": str(row.get("location") or location),
                "type": _infer_type(title + " " + str(row.get("job_type") or ""), ""),
                "summary": desc,
                "url": url,
                "source": "jobspy_linkedin",
            })
        log.info(f"JobSpy LinkedIn [{keywords}]: {len(jobs)} jobs.")
        return jobs
    except Exception as e:
        log.warning(f"JobSpy search failed [{keywords}]: {e}")
        return []


# ── SerpAPI Google Jobs ───────────────────────────────────────────────────────

_SERPAPI_BASE = "https://serpapi.com/search"


def search_serpapi(keywords: str, api_key: str, location: str = "Sydney, New South Wales, Australia", max_results: int = 10) -> list:
    """Search Google Jobs via SerpAPI. Returns individual listings with company names + direct apply links.
    Free tier: 100 searches/month. Set SERPAPI_API_KEY env var.
    """
    q = keywords if "sydney" in keywords.lower() else keywords + " Sydney"
    params = {
        "engine": "google_jobs",
        "q": q,
        "location": location,
        "api_key": api_key,
        "hl": "en",
    }
    jobs = []
    try:
        resp = requests.get(_SERPAPI_BASE, params=params, timeout=30)
        resp.raise_for_status()
        for item in resp.json().get("jobs_results", [])[:max_results]:
            apply_options = item.get("apply_options", [])
            url = apply_options[0].get("link", "") if apply_options else item.get("share_link", "")
            company = item.get("company_name", "").strip()
            title = item.get("title", "").strip()
            desc = item.get("description", "")[:400]
            if not title:
                continue
            jobs.append({
                "id": _make_id("serpapi", url or title + company),
                "title": title,
                "company": company,
                "location": item.get("location", location),
                "type": _infer_type(title + " " + desc, ""),
                "summary": desc,
                "url": url,
                "source": "serpapi",
            })
        log.info(f"SerpAPI [{keywords}]: {len(jobs)} jobs.")
    except requests.HTTPError as e:
        log.warning(f"SerpAPI search failed [{keywords}]: {e}")
    except Exception as e:
        log.warning(f"SerpAPI search failed [{keywords}]: {e}")
    return jobs


# ── Exa Python SDK (SEEK individual listings) ────────────────────────────────

_EXA_STARTUP_DOMAINS = [
    "wellfound.com",
    "jobs.lever.co",
    "boards.greenhouse.io",
    "job-boards.greenhouse.io",
    "apply.workable.com",
    "careers.smartrecruiters.com",
]


def search_exa_startups(keywords: str, api_key: str, max_results: int = 10) -> list:
    """Search startup ATS platforms via Exa Python SDK (Wellfound, Lever, Greenhouse, Workable).
    Covers mid-size/startup roles that Adzuna and LinkedIn miss.
    Requires: pip install exa-py. Set EXA_API_KEY env var. Free: 1000 searches/month.
    """
    try:
        from exa_py import Exa
    except ImportError:
        log.warning("exa-py not installed — skipping Exa startups. Run: pip install exa-py")
        return []
    try:
        exa = Exa(api_key=api_key)
        results = exa.search(
            query=f"{keywords} Sydney Australia",
            include_domains=_EXA_STARTUP_DOMAINS,
            num_results=max_results,
            contents={"text": {"maxCharacters": 600}},
        )
        jobs = []
        for r in results.results:
            url = r.url or ""
            # Drop category/listing pages — keep only individual job URLs
            if "wellfound.com" in url and not re.search(r"/jobs/\d+", url):
                continue
            if re.search(r"greenhouse\.io/[^/]+$", url):
                continue
            text = r.text or ""
            title = r.title or ""
            company = ""
            # Strip common suffixes and prefixes
            for suffix in [" | Wellfound", " - Wellfound", " | Greenhouse", " - Jobs", " - Apply"]:
                title = title.replace(suffix, "").strip()
            if title.lower().startswith("job application for "):
                title = title[len("job application for "):].strip()
            # Drop generic page titles (e.g. "Careers at Figma", "Jobs at IMC")
            _generic = ("careers", "jobs", "apply", "job application", "current openings", "open positions")
            if any(title.lower().strip().startswith(g) for g in _generic):
                continue
            # Wellfound/Workable: "Role at Company"
            if " at " in title:
                parts = title.rsplit(" at ", 1)
                title, company = parts[0].strip(), parts[1].strip()
            # Lever: "Company - Role Title"
            elif "lever.co" in url and " - " in title:
                parts = title.split(" - ", 1)
                company, title = parts[0].strip(), parts[1].strip()
            # Greenhouse: extract from URL path jobs.greenhouse.io/company/jobs/ID
            elif not company and "greenhouse.io" in url:
                m = re.search(r"greenhouse\.io/([^/]+)/jobs/", url)
                if m:
                    company = m.group(1).replace("-", " ").title()
            jobs.append({
                "id": _make_id("exa_startup", url),
                "title": title,
                "company": company,
                "location": "Sydney, NSW",
                "type": _infer_type(title + " " + text[:200], ""),
                "summary": text[:500],
                "url": url,
                "source": "exa_startup",
            })
        log.info(f"Exa startups [{keywords}]: {len(jobs)} listings.")
        return jobs
    except Exception as e:
        log.warning(f"Exa startup search failed [{keywords}]: {e}")
        return []


# ── Orchestrated multi-source search ─────────────────────────────────────────

def run_searches(config: dict, extra_searches: list | None = None) -> tuple[list, dict]:
    """
    Run all enabled searches.

    extra_searches: AI-generated keyword clusters to merge with config searches.
    Returns (jobs, keyword_map) where keyword_map maps job_id → keyword that first found it.
    """
    sources = {s["id"] for s in config.get("sources", []) if s.get("enabled")}

    # Merge static config searches with AI-generated ones; static goes first
    static = [s for s in config.get("searches", []) if s.get("enabled")]
    generated = extra_searches or []
    all_searches = static + generated

    all_jobs: list = []
    seen_ids: set = set()
    keyword_map: dict = {}  # job_id → keyword cluster that first found it

    def _add(job: dict, keyword: str):
        if job["id"] not in seen_ids:
            all_jobs.append(job)
            seen_ids.add(job["id"])
            keyword_map[job["id"]] = keyword

    # Adzuna: one call per keyword search; drop category-level / no-company results
    if sources & {"adzuna_au", "indeed_au", "seek_au"}:
        for search in all_searches:
            kw = search["keywords"]
            for job in search_adzuna(kw, search.get("job_type", "")):
                if _is_valid_adzuna_job(job):
                    _add(job, kw)
                else:
                    log.debug(f"Adzuna: dropped low-quality result [{job.get('title')}] url={job.get('url')}")

    # GradConnection: category-driven scrape (not keyword-driven)
    if "gradconnection_au" in sources:
        for job in search_gradconnection():
            _add(job, "gradconnection")

    # JobSpy LinkedIn: one call per keyword search
    if "jobspy_au" in sources:
        for search in all_searches:
            kw = search["keywords"]
            for job in search_jobspy(kw):
                _add(job, kw)

    # Exa startup ATS boards: Wellfound, Lever, Greenhouse, Workable — mid-size/startup roles
    if "exa_startup_au" in sources:
        exa_key = os.environ.get("EXA_API_KEY", "")
        if not exa_key:
            log.warning("EXA_API_KEY not set — skipping Exa startup source.")
        else:
            for search in all_searches:
                kw = search["keywords"]
                for job in search_exa_startups(kw, exa_key):
                    _add(job, kw)

    # SerpAPI Google Jobs: one call per keyword search
    if "serpapi_au" in sources:
        api_key = os.environ.get("SERPAPI_API_KEY", "")
        if not api_key:
            log.warning("SERPAPI_API_KEY not set — skipping SerpAPI source.")
        else:
            for search in all_searches:
                kw = search["keywords"]
                for job in search_serpapi(kw, api_key):
                    _add(job, kw)

    log.info(f"Scout: {len(all_jobs)} raw jobs total ({len(all_searches)} keyword clusters, {len(generated)} generated).")
    return all_jobs, keyword_map
