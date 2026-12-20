"""
ResumeMatch job finder.

Public API (unchanged, so existing code keeps working):
    search_public_jobs(roles, location="", max_results=150) -> (jobs, errors)
    get_platform_links(roles, location="")                  -> {site name: url}

New:
    get_platform_link_groups(roles, location="")            -> {group: {site: url}}
    SOURCES                                                  -> names of live job sources

Optional: set ADZUNA_APP_ID and ADZUNA_APP_KEY (free at developer.adzuna.com)
to add Adzuna's India listings. ADZUNA_COUNTRY defaults to "in".
"""

import os
import re
import time
import threading
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; ResumeMatchJobFinder/2.0)"}
TIMEOUT = 15
CACHE_TTL = 600  # seconds; global feeds are reused for 10 minutes

# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------
_session = requests.Session()
_session.headers.update(HEADERS)
_retry = Retry(total=2, backoff_factor=0.5, status_forcelist=(429, 500, 502, 503, 504))
_session.mount("https://", HTTPAdapter(max_retries=_retry))
_session.mount("http://", HTTPAdapter(max_retries=_retry))

_cache, _cache_lock = {}, threading.Lock()


def _get(url, **kwargs):
    response = _session.get(url, timeout=TIMEOUT, **kwargs)
    response.raise_for_status()
    return response


def _cached(key, fn, ttl=CACHE_TTL):
    """Cache whole-feed downloads so Streamlit reruns don't hammer the APIs."""
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    value = fn()
    with _cache_lock:
        _cache[key] = (now, value)
    return value


# --------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------
def clean_html(value):
    return BeautifulSoup(value or "", "html.parser").get_text(" ", strip=True)


def extract_public_contacts(text):
    """Only extracts contact details explicitly published in the job description."""
    text = text or ""
    emails = sorted({
        e for e in re.findall(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", text, re.I)
        if not e.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".svg"))
    })
    phones = sorted(set(re.findall(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{9}(?!\d)", text)))
    return ", ".join(emails[:3]), ", ".join(phones[:3])


def extract_experience(text):
    text = text or ""
    m = re.search(r"(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s*\+?\s*(?:years?|yrs?)", text, re.I)
    if m:
        return f"{m.group(1)}-{m.group(2)} years"
    m = re.search(r"(\d{1,2})\s*\+?\s*(?:years?|yrs?)(?:\s+of)?\s+(?:relevant\s+|work\s+|professional\s+)?experience", text, re.I)
    if m:
        return f"{m.group(1)}+ years"
    if re.search(r"\b(fresher|freshers|entry[- ]level|graduate trainee|no experience)\b", text, re.I):
        return "Fresher / entry level"
    return "Not specified"


def extract_salary(text):
    m = re.search(
        r"(?:₹|Rs\.?|INR|\$|USD|€|EUR|£|GBP)\s?[\d,.]+\s?[kKmM]?"
        r"(?:\s?(?:-|–|to)\s?(?:₹|Rs\.?|INR|\$|USD|€|EUR|£|GBP)?\s?[\d,.]+\s?[kKmM]?)?"
        r"(?:\s?(?:LPA|lakhs?|per year|/year|/yr|per month|/month|a year|annually))?",
        text or "",
    )
    return m.group(0).strip() if m and re.search(r"\d{2,}", m.group(0)) else ""


def _fmt_salary(low, high, currency=""):
    def num(v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return ""
        return f"{v:,.0f}" if v else ""
    lo, hi = num(low), num(high)
    cur = f"{currency} " if currency else ""
    if lo and hi:
        return f"{cur}{lo} - {hi}"
    return f"{cur}{lo or hi}" if (lo or hi) else ""


def _to_iso(value):
    """Normalise epoch / ISO / RFC-822 dates to YYYY-MM-DD (sortable)."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
            ts = float(value)
            if ts > 1e11:
                ts /= 1000
            return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
        s = str(value).strip()
        try:
            return parsedate_to_datetime(s).strftime("%Y-%m-%d")
        except (TypeError, ValueError):
            pass
        return datetime.fromisoformat(s.replace("Z", "+00:00")).strftime("%Y-%m-%d")
    except Exception:
        return str(value)[:10]


_REMOTE_RE = re.compile(r"\b(remote|anywhere|worldwide|work from home|wfh)\b", re.I)


def normalize_job(title, company, location, description, url, source,
                  posted=None, salary=None, remote=False, experience=None):
    desc = clean_html(description)
    email, phone = extract_public_contacts(desc)
    location = (location or "").strip()
    is_remote = bool(remote) or bool(_REMOTE_RE.search(location))
    return {
        "title": (title or "").strip() or "Untitled role",
        "company": (company or "").strip() or "Company not specified",
        "location": location or ("Remote" if is_remote else "Not specified"),
        "description": desc[:5000],
        "job_url": url or "",
        "source": source,
        "posted": _to_iso(posted),
        "salary": salary or extract_salary(desc),
        "experience": experience or extract_experience(desc),
        "email": email,
        "phone": phone,
        "remote": is_remote,
    }


# --------------------------------------------------------------------------
# Sources. Each returns a list of normalised jobs.
# --------------------------------------------------------------------------
def fetch_arbeitnow():
    payload = _cached("arbeitnow", lambda: _get("https://www.arbeitnow.com/api/job-board-api").json())
    return [
        normalize_job(
            i.get("title"), i.get("company_name"), i.get("location"),
            i.get("description"), i.get("url"), "Arbeitnow",
            i.get("created_at"), remote=i.get("remote", False),
        )
        for i in payload.get("data", [])
    ]


def fetch_remotive(keyword):
    data = _cached(
        f"remotive:{keyword.lower()}",
        lambda: _get("https://remotive.com/api/remote-jobs",
                     params={"search": keyword, "limit": 50}).json(),
    )
    return [
        normalize_job(
            i.get("title"), i.get("company_name"), i.get("candidate_required_location"),
            i.get("description"), i.get("url"), "Remotive",
            i.get("publication_date"), i.get("salary"), remote=True,
        )
        for i in data.get("jobs", [])
    ]


def fetch_remoteok():
    data = _cached("remoteok", lambda: _get("https://remoteok.com/api").json())
    out = []
    for i in data:
        if not isinstance(i, dict) or not i.get("position"):
            continue  # first element is a legal notice
        out.append(normalize_job(
            i.get("position"), i.get("company"), i.get("location") or "Remote",
            i.get("description"), i.get("url") or i.get("apply_url"), "RemoteOK",
            i.get("date") or i.get("epoch"),
            _fmt_salary(i.get("salary_min"), i.get("salary_max"), "USD"), remote=True,
        ))
    return out


def fetch_jobicy(keyword):
    data = _cached(
        f"jobicy:{keyword.lower()}",
        lambda: _get("https://jobicy.com/api/v2/remote-jobs",
                     params={"count": 50, "tag": keyword}).json(),
    )
    return [
        normalize_job(
            i.get("jobTitle"), i.get("companyName"), i.get("jobGeo"),
            i.get("jobDescription") or i.get("jobExcerpt"), i.get("url"), "Jobicy",
            i.get("pubDate"),
            _fmt_salary(i.get("salaryMin"), i.get("salaryMax"), i.get("salaryCurrency")),
            remote=True,
        )
        for i in data.get("jobs", [])
    ]


def fetch_himalayas(keyword):
    data = _cached(
        f"himalayas:{keyword.lower()}",
        lambda: _get("https://himalayas.app/jobs/api/search",
                     params={"q": keyword, "limit": 50}).json(),
    )
    out = []
    for i in data.get("jobs", []):
        loc = i.get("locationRestrictions")
        loc = ", ".join(loc) if isinstance(loc, list) else (loc or "Worldwide")
        out.append(normalize_job(
            i.get("title"), i.get("companyName"), loc,
            i.get("description") or i.get("excerpt"),
            i.get("applicationLink") or i.get("guid"), "Himalayas",
            i.get("pubDate"),
            _fmt_salary(i.get("minSalary"), i.get("maxSalary"), i.get("currency")),
            remote=True, experience=i.get("seniority") and str(i.get("seniority")).title(),
        ))
    return out


def fetch_workingnomads():
    data = _cached("workingnomads",
                   lambda: _get("https://www.workingnomads.com/api/exposed_jobs/").json())
    return [
        normalize_job(
            i.get("title"), i.get("company_name"), i.get("location") or "Remote",
            i.get("description"), i.get("url"), "Working Nomads",
            i.get("pub_date"), remote=True,
        )
        for i in data if isinstance(i, dict)
    ]


_WWR_FEEDS = [
    "https://weworkremotely.com/remote-jobs.rss",
    "https://weworkremotely.com/categories/remote-programming-jobs.rss",
    "https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss",
    "https://weworkremotely.com/categories/remote-design-jobs.rss",
    "https://weworkremotely.com/categories/remote-product-jobs.rss",
    "https://weworkremotely.com/categories/remote-customer-support-jobs.rss",
    "https://weworkremotely.com/categories/remote-sales-and-marketing-jobs.rss",
]


def fetch_weworkremotely():
    def download():
        items = []
        for feed in _WWR_FEEDS:
            try:
                root = ET.fromstring(_get(feed).content)
            except Exception:
                continue  # one broken category feed shouldn't kill the source
            for node in root.iter("item"):
                items.append({c.tag: (c.text or "") for c in node})
        return items

    out = []
    for i in _cached("wwr", download):
        raw_title = i.get("title", "")
        company, _, title = raw_title.partition(":")
        if not title:
            company, title = "", raw_title
        out.append(normalize_job(
            title, company, i.get("region") or "Remote", i.get("description"),
            i.get("link"), "We Work Remotely", i.get("pubDate"), remote=True,
        ))
    return out


def fetch_themuse():
    def download():
        jobs = []
        for page in (1, 2, 3):
            jobs.extend(_get("https://www.themuse.com/api/public/jobs",
                             params={"page": page}).json().get("results", []))
        return jobs

    out = []
    for i in _cached("themuse", download):
        locs = ", ".join(l.get("name", "") for l in i.get("locations", []))
        levels = ", ".join(l.get("name", "") for l in i.get("levels", []))
        out.append(normalize_job(
            i.get("name"), (i.get("company") or {}).get("name"), locs,
            i.get("contents"), (i.get("refs") or {}).get("landing_page"), "The Muse",
            i.get("publication_date"), experience=levels or None,
        ))
    return out


def fetch_adzuna(keyword, location=""):
    """Optional: needs ADZUNA_APP_ID and ADZUNA_APP_KEY. Strong for India listings."""
    app_id, app_key = os.getenv("ADZUNA_APP_ID"), os.getenv("ADZUNA_APP_KEY")
    if not (app_id and app_key):
        return []
    country = os.getenv("ADZUNA_COUNTRY", "in")
    params = {"app_id": app_id, "app_key": app_key, "results_per_page": 50,
              "what": keyword, "content-type": "application/json"}
    if location:
        params["where"] = location.split(",")[0].strip()
    data = _cached(
        f"adzuna:{country}:{keyword.lower()}:{params.get('where', '')}",
        lambda: _get(f"https://api.adzuna.com/v1/api/jobs/{country}/search/1", params=params).json(),
    )
    return [
        normalize_job(
            i.get("title"), (i.get("company") or {}).get("display_name"),
            (i.get("location") or {}).get("display_name"), i.get("description"),
            i.get("redirect_url"), "Adzuna", i.get("created"),
            _fmt_salary(i.get("salary_min"), i.get("salary_max")),
        )
        for i in data.get("results", [])
    ]


SOURCES = ["Arbeitnow", "Remotive", "RemoteOK", "Jobicy", "Himalayas",
           "Working Nomads", "We Work Remotely", "The Muse", "Adzuna (optional key)"]


# --------------------------------------------------------------------------
# Ranking and filtering
# --------------------------------------------------------------------------
_STOP = {"and", "or", "the", "of", "for", "a", "an", "in", "at", "to", "with", "senior", "junior", "jr", "sr"}
_LOCATION_ALIASES = {
    "bangalore": ["bengaluru"], "bengaluru": ["bangalore"],
    "gurgaon": ["gurugram"], "gurugram": ["gurgaon"],
    "mumbai": ["bombay", "navi mumbai"], "delhi": ["new delhi", "ncr", "noida", "gurgaon", "gurugram"],
    "pune": ["pimpri"], "ahmedabad": ["gandhinagar", "gujarat"],
    "india": ["bangalore", "bengaluru", "mumbai", "delhi", "pune", "hyderabad", "chennai",
              "kolkata", "ahmedabad", "noida", "gurgaon", "gurugram"],
}


def _tokens(text):
    return [t for t in re.findall(r"[a-z0-9+#.]+", (text or "").lower()) if t not in _STOP and len(t) > 1]


def score_job(job, roles):
    """0 = unrelated. Higher = better match. Title matches count far more than description."""
    title, desc = job["title"].lower(), job["description"].lower()
    best = 0
    for role in roles:
        role_l = role.lower().strip()
        toks = _tokens(role_l)
        if not toks:
            continue
        in_title = sum(t in title for t in toks)
        in_desc = sum(t in desc for t in toks)
        if role_l in title:
            score = 10
        elif in_title == len(toks):
            score = 7
        elif (in_title + in_desc) / len(toks) >= 0.5 and in_title:
            score = 3 + in_title * 2
        elif in_desc == len(toks):
            score = 2
        else:
            score = 0
        if score and role_l in desc:
            score += 1
        best = max(best, score)
    return best


def _location_terms(location):
    terms = {x.strip().lower() for x in (location or "").split(",") if x.strip()}
    for t in list(terms):
        terms.update(_LOCATION_ALIASES.get(t, []))
    return terms


def _dedupe(jobs):
    """Drop duplicates (same URL or same title+company); keep the remote flag if any copy has it."""
    unique, by_url, by_key = [], {}, {}
    for job in jobs:
        key = (re.sub(r"\W+", "", job["title"].lower()), re.sub(r"\W+", "", job["company"].lower()))
        url = job["job_url"].split("?")[0].rstrip("/")
        first = by_url.get(url) if url else None
        first = first or by_key.get(key)
        if first:
            first["remote"] = first["remote"] or job["remote"]
            continue
        if url:
            by_url[url] = job
        by_key[key] = job
        unique.append(job)
    return unique


def search_public_jobs(roles, location="", max_results=150):
    if isinstance(roles, str):
        roles = [x.strip() for x in roles.split(",") if x.strip()]
    roles = [r for r in roles if r][:4]
    search_roles = roles[:3]

    # Whole-feed sources, then per-role search sources.
    tasks = [
        ("Arbeitnow", fetch_arbeitnow, ()),
        ("RemoteOK", fetch_remoteok, ()),
        ("Working Nomads", fetch_workingnomads, ()),
        ("We Work Remotely", fetch_weworkremotely, ()),
        ("The Muse", fetch_themuse, ()),
    ]
    for role in search_roles:
        tasks += [
            (f"Remotive ({role})", fetch_remotive, (role,)),
            (f"Jobicy ({role})", fetch_jobicy, (role,)),
            (f"Himalayas ({role})", fetch_himalayas, (role,)),
            (f"Adzuna ({role})", fetch_adzuna, (role, location)),
        ]

    all_jobs, errors = [], []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(fn, *args): name for name, fn, args in tasks}
        for fut in as_completed(futures):
            try:
                all_jobs.extend(fut.result())
            except Exception as exc:
                errors.append(f"{futures[fut]}: {exc}")

    jobs = _dedupe(all_jobs)

    # Relevance: drop unrelated listings from the unfiltered feeds.
    if roles:
        for job in jobs:
            job["score"] = score_job(job, roles)
        jobs = [j for j in jobs if j["score"] > 0]
    else:
        for job in jobs:
            job["score"] = 0

    # Location filter is deliberately permissive for remote jobs.
    terms = _location_terms(location)
    if terms:
        jobs = [
            j for j in jobs
            if j["remote"] or any(t in f"{j['location']} {j['description'][:1500]}".lower() for t in terms)
        ]

    jobs.sort(key=lambda j: (j["score"], j["posted"] or ""), reverse=True)
    return jobs[:max_results], errors


# --------------------------------------------------------------------------
# Deep links to sites that can't be queried without logging in
# --------------------------------------------------------------------------
def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def _google_site(domain, query, location):
    q = quote_plus(f"site:{domain} {query} {location}".strip())
    return f"https://www.google.com/search?q={q}"


def get_platform_link_groups(roles, location=""):
    if isinstance(roles, str):
        roles = [x.strip() for x in roles.split(",") if x.strip()]
    query = " OR ".join(roles[:3]) if len(roles) > 1 else (roles[0] if roles else "")
    first = roles[0] if roles else query
    location = (location or "").split(",")[0].strip()
    q, qq, ql = quote_plus(f"{query} {location}".strip()), quote_plus(query), quote_plus(location)
    role_slug, loc_slug = _slug(first), _slug(location)
    jobs_in = f"{role_slug}-jobs-in-{loc_slug}" if loc_slug else f"{role_slug}-jobs"

    return {
        "Major job boards": {
            "Google Jobs": f"https://www.google.com/search?q={q}&ibp=htl;jobs",
            "LinkedIn": f"https://www.linkedin.com/jobs/search/?keywords={qq}&location={ql}",
            "Indeed": f"https://in.indeed.com/jobs?q={qq}&l={ql}",
            "Glassdoor": f"https://www.glassdoor.co.in/Job/jobs.htm?sc.keyword={qq}&locKeyword={ql}",
            "Naukri": f"https://www.naukri.com/{jobs_in}",
            "Foundit (Monster)": f"https://www.foundit.in/srp/results?query={qq}&locations={ql}",
            "Shine": f"https://www.shine.com/job-search/{jobs_in}",
            "TimesJobs": f"https://www.timesjobs.com/candidate/job-search.html?searchType=personalizedSearch&from=submit&txtKeywords={qq}&txtLocation={ql}",
        },
        "Freshers and internships": {
            "Internshala": f"https://internshala.com/jobs/{jobs_in}/",
            "Freshersworld": _google_site("freshersworld.com", query, location),
            "Apna": _google_site("apna.co", query, location),
        },
        "Startups and tech": {
            "Wellfound": _google_site("wellfound.com/jobs", query, location),
            "Instahyre": _google_site("instahyre.com", query, location),
            "Cutshort": _google_site("cutshort.io", query, location),
            "Hirist": _google_site("hirist.tech", query, location),
            "Y Combinator": f"https://www.workatastartup.com/jobs?query={qq}",
            "Hacker News jobs": f"https://hn.algolia.com/?q={qq}&type=story&dateRange=pastMonth&prefix=false&query={qq}%20hiring",
        },
        "Remote work": {
            "RemoteOK": f"https://remoteok.com/remote-{role_slug}-jobs",
            "We Work Remotely": f"https://weworkremotely.com/remote-jobs/search?term={qq}",
            "Himalayas": f"https://himalayas.app/jobs?q={qq}",
            "Remotive": f"https://remotive.com/remote-jobs/search?query={qq}",
            "Jobicy": f"https://jobicy.com/?search_keywords={qq}",
            "Working Nomads": f"https://www.workingnomads.com/jobs?tag={quote_plus(_slug(first))}",
        },
        "Government jobs": {
            "Free Job Alert": _google_site("freejobalert.com", query, location),
            "NCS (National Career Service)": "https://www.ncs.gov.in/",
        },
    }


def get_platform_links(roles, location=""):
    """Flat {site: url} dict, kept for backwards compatibility."""
    flat = {}
    for group in get_platform_link_groups(roles, location).values():
        flat.update(group)
    return flat
