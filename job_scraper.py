"""
Fetches job listings from multiple sources.

City mode (city selected):
  - Jobs MUST be physically in that city. Remote = rejected. No exceptions.
  - Czech portals (Prague) + ArbeitNow with city filter
  - ALL portal results title-filtered by role keywords BEFORE returning
  - WWR / RemoteOK / Remotive SKIPPED entirely

No-city mode:
  - All sources, no location filter

resolve_apply_url(): fetches job detail page → extracts direct company apply URL.
"""

import re
import time
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import List, Set, Optional


# Safe console print for Windows cp1252 terminals — defined first, used everywhere below
def _p(msg: str) -> None:
    try:
        print(msg)
    except UnicodeEncodeError:
        print(msg.encode("ascii", "replace").decode())


try:
    from bs4 import BeautifulSoup
    _HAS_BS4 = True
except ImportError:
    _HAS_BS4 = False
    _p("[WARNING] beautifulsoup4 not installed — run: py -m pip install beautifulsoup4")

try:
    import feedparser
    _HAS_FEEDPARSER = True
except ImportError:
    _HAS_FEEDPARSER = False



# ---------------------------------------------------------------------------
# Job dataclass
# ---------------------------------------------------------------------------

@dataclass
class Job:
    title: str
    company: str
    location: str
    description: str
    url: str          # job board listing URL
    source: str
    apply_url: str = ""   # direct company apply URL (resolved later)
    tags: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# EU capital city list + city variant matching
# ---------------------------------------------------------------------------

EU_CAPITALS = [
    "Prague (Czech Republic)",
    "Vienna (Austria)",
    "Brussels (Belgium)",
    "Sofia (Bulgaria)",
    "Zagreb (Croatia)",
    "Nicosia (Cyprus)",
    "Copenhagen (Denmark)",
    "Tallinn (Estonia)",
    "Helsinki (Finland)",
    "Paris (France)",
    "Berlin (Germany)",
    "Athens (Greece)",
    "Budapest (Hungary)",
    "Dublin (Ireland)",
    "Rome (Italy)",
    "Riga (Latvia)",
    "Vilnius (Lithuania)",
    "Luxembourg City (Luxembourg)",
    "Valletta (Malta)",
    "Amsterdam (Netherlands)",
    "Warsaw (Poland)",
    "Lisbon (Portugal)",
    "Bucharest (Romania)",
    "Bratislava (Slovakia)",
    "Ljubljana (Slovenia)",
    "Madrid (Spain)",
    "Stockholm (Sweden)",
]

_CITY_VARIANTS: dict = {
    "prague":          ["prague", "praha", "prague 1", "prague 2"],
    "vienna":          ["vienna", "wien"],
    "brussels":        ["brussels", "bruxelles", "brussel", "brüssel"],
    "sofia":           ["sofia"],
    "zagreb":          ["zagreb"],
    "nicosia":         ["nicosia", "lefkosia"],
    "copenhagen":      ["copenhagen", "københavn", "kobenhavn"],
    "tallinn":         ["tallinn"],
    "helsinki":        ["helsinki"],
    "paris":           ["paris"],
    "berlin":          ["berlin"],
    "athens":          ["athens", "athina"],
    "budapest":        ["budapest"],
    "dublin":          ["dublin"],
    "rome":            ["rome", "roma"],
    "riga":            ["riga"],
    "vilnius":         ["vilnius"],
    "luxembourg city": ["luxembourg"],
    "valletta":        ["valletta", "malta"],
    "amsterdam":       ["amsterdam"],
    "warsaw":          ["warsaw", "warszawa"],
    "lisbon":          ["lisbon", "lisboa"],
    "bucharest":       ["bucharest"],
    "bratislava":      ["bratislava"],
    "ljubljana":       ["ljubljana"],
    "madrid":          ["madrid"],
    "stockholm":       ["stockholm"],
}

# Country fallback: "Belgium" listed → accept for Brussels search
_CITY_TO_COUNTRY: dict = {
    "prague":          ["czech republic", "czechia"],
    "vienna":          ["austria", "österreich"],
    "brussels":        ["belgium", "belgique", "belgië"],
    "sofia":           ["bulgaria"],
    "zagreb":          ["croatia", "hrvatska"],
    "nicosia":         ["cyprus"],
    "copenhagen":      ["denmark", "danmark"],
    "tallinn":         ["estonia", "eesti"],
    "helsinki":        ["finland", "suomi"],
    "paris":           ["france"],
    "berlin":          ["germany", "deutschland"],
    "athens":          ["greece", "hellas"],
    "budapest":        ["hungary", "magyarország"],
    "dublin":          ["ireland"],
    "rome":            ["italy", "italia"],
    "riga":            ["latvia", "latvija"],
    "vilnius":         ["lithuania", "lietuva"],
    "luxembourg city": ["luxembourg"],
    "valletta":        ["malta"],
    "amsterdam":       ["netherlands", "nederland", "holland"],
    "warsaw":          ["poland", "polska"],
    "lisbon":          ["portugal"],
    "bucharest":       ["romania"],
    "bratislava":      ["slovakia", "slovensko"],
    "ljubljana":       ["slovenia", "slovenija"],
    "madrid":          ["spain", "españa"],
    "stockholm":       ["sweden", "sverige"],
}

_REMOTE_KEYWORDS = {
    "remote", "worldwide", "anywhere", "global", "home office",
    "wfh", "fully remote", "distributed", "various",
}


def extract_city_key(city_display: str) -> str:
    """'Prague (Czech Republic)' → 'prague'"""
    return city_display.split("(")[0].strip().lower()


def is_city_match(job_location: str, target_city: str) -> bool:
    """
    Two-level match. Remote → always False.
    Level 1: city name/variant in location string  (Praha → Prague)
    Level 2: country name in location string        (Belgium → Brussels)
    """
    if not target_city:
        return True
    loc = job_location.lower().strip()
    if any(rw in loc for rw in _REMOTE_KEYWORDS):
        return False
    city_key = extract_city_key(target_city)
    if any(v in loc for v in _CITY_VARIANTS.get(city_key, [city_key])):
        return True
    if any(c in loc for c in _CITY_TO_COUNTRY.get(city_key, [])):
        return True
    return False


# ---------------------------------------------------------------------------
# Role keyword helpers
# ---------------------------------------------------------------------------

_STOPWORDS = {"and", "the", "for", "with", "in", "at", "of", "to", "a", "an"}

def build_role_keywords(role: str) -> List[str]:
    role_lower = role.lower().strip()
    # Also split on / and - for compound terms like "ui/ux"
    role_normalized = re.sub(r"[/\-]", " ", role_lower)
    keywords = [role_lower]
    for word in role_normalized.split():
        if len(word) >= 2 and word not in _STOPWORDS and word not in keywords:
            keywords.append(word)
    return keywords


def matches_role(title: str, keywords: List[str]) -> bool:
    """Title must contain at least one role keyword. Prevents cross-domain contamination."""
    t = title.lower()
    for kw in keywords:
        if len(kw) <= 3:
            if re.search(rf"\b{re.escape(kw)}\b", t):
                return True
        else:
            if kw in t:
                return True
    return False


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,cs;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# ATS / job platform domains — used to detect direct apply links
_ATS_DOMAINS = [
    "workable.com", "greenhouse.io", "lever.co", "smartrecruiters.com",
    "bamboohr.com", "ashbyhq.com", "recruitee.com", "teamtailor.com",
    "personio.com", "breezy.hr", "jobvite.com", "icims.com",
    "successfactors.com", "taleo.net", "workday.com", "oracle.com/taleo",
    "recooty.com", "pinpointhq.com", "potentialpark.com",
]

_JOB_BOARD_DOMAINS = [
    "profesia.cz", "jobs.cz", "jobspin.cz", "expats.cz", "startupjobs.cz",
    "arbeitnow.com", "jobicy.com", "remotive.com", "weworkremotely.com",
    "remoteok.com", "linkedin.com", "indeed.com", "glassdoor.com",
]


def _get_html(url: str, params: dict = None, timeout: int = 7) -> Optional["BeautifulSoup"]:
    if not _HAS_BS4:
        return None
    try:
        resp = requests.get(url, params=params, headers=_HEADERS, timeout=timeout)
        resp.raise_for_status()
        return BeautifulSoup(resp.text, "html.parser")
    except Exception as e:
        _p(f"  [HTTP] {url[:60]} -> {e}")
        return None


def _text(el) -> str:
    return el.get_text(separator=" ", strip=True) if el else ""


def _href(el, base: str = "") -> str:
    if not el:
        return ""
    h = el.get("href", "")
    if h and not h.startswith("http"):
        h = base.rstrip("/") + "/" + h.lstrip("/")
    return h


# ---------------------------------------------------------------------------
# Direct apply URL resolver
# ---------------------------------------------------------------------------

def resolve_apply_url(job: Job) -> str:
    """
    Fetch the job detail page and try to find the company's direct apply URL.
    Falls back to the job board URL if nothing is found.
    Runs in ~1-2 seconds per job (called in parallel for top N only).
    """
    if not job.url or not _HAS_BS4:
        return job.url

    try:
        soup = _get_html(job.url, timeout=12)
        if not soup:
            return job.url

        all_links = soup.find_all("a", href=True)

        # Priority 1: link to known ATS platform
        for a in all_links:
            href = a.get("href", "")
            if not href.startswith("http"):
                continue
            if any(ats in href for ats in _ATS_DOMAINS):
                return href

        # Priority 2: link that goes outside the current job board domain
        apply_text_keywords = {
            "apply", "reagovať", "prihlásit", "odeslat", "bewirb",
            "postuler", "solliciteer", "søg", "hae", "szukaj",
        }
        current_board = next(
            (d for d in _JOB_BOARD_DOMAINS if d in job.url), ""
        )
        for a in all_links:
            href = a.get("href", "")
            link_text = a.get_text(strip=True).lower()
            if not href.startswith("http"):
                continue
            if current_board and current_board in href:
                continue
            if any(d in href for d in _JOB_BOARD_DOMAINS):
                continue
            if any(kw in link_text for kw in apply_text_keywords):
                return href

        # Priority 3: any external link (company careers page)
        for a in all_links:
            href = a.get("href", "")
            if not href.startswith("http"):
                continue
            if current_board and current_board in href:
                continue
            if any(d in href for d in _JOB_BOARD_DOMAINS):
                continue
            if any(p in href for p in ["/career", "/jobs", "/vacancy", "/position", "/apply"]):
                return href

    except Exception:
        pass

    return job.url


def resolve_apply_urls_parallel(jobs: List[Job], max_workers: int = 5) -> List[Job]:
    """Resolve direct apply URLs for a list of jobs in parallel."""
    if not jobs:
        return jobs

    _p(f"[Resolver] Fetching direct apply URLs for {len(jobs)} jobs...")

    def _resolve(job: Job) -> Job:
        job.apply_url = resolve_apply_url(job)
        return job

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(_resolve, job): job for job in jobs}
        resolved = []
        for future in as_completed(futures):
            try:
                resolved.append(future.result())
            except Exception:
                resolved.append(futures[future])

    # Restore original order
    order = {id(j): i for i, j in enumerate(jobs)}
    resolved.sort(key=lambda j: order.get(id(j), 999))
    return resolved


# ---------------------------------------------------------------------------
# LinkedIn country subdomain mapping for EU capitals
_LINKEDIN_SUBDOMAIN: dict = {
    "prague":          "cz",
    "vienna":          "at",
    "brussels":        "be",
    "sofia":           "bg",
    "zagreb":          "hr",
    "nicosia":         "cy",
    "copenhagen":      "dk",
    "tallinn":         "ee",
    "helsinki":        "fi",
    "paris":           "fr",
    "berlin":          "de",
    "athens":          "gr",
    "budapest":        "hu",
    "dublin":          "ie",
    "rome":            "it",
    "riga":            "lv",
    "vilnius":         "lt",
    "luxembourg city": "lu",
    "valletta":        "mt",
    "amsterdam":       "nl",
    "warsaw":          "pl",
    "lisbon":          "pt",
    "bucharest":       "ro",
    "bratislava":      "sk",
    "ljubljana":       "si",
    "madrid":          "es",
    "stockholm":       "se",
}


def fetch_linkedin_jobs(
    roles: List[str],
    keywords: List[str],
    city_key: str = "prague",
    city_display: str = "Prague",
    limit: int = 25,
) -> List[Job]:
    """
    LinkedIn guest API (no auth required):
    https://{country}.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search
    Returns 10 jobs per page; we fetch up to 3 pages.
    """
    if not _HAS_BS4:
        return []
    country_code = _LINKEDIN_SUBDOMAIN.get(city_key, "www")
    base = f"https://{country_code}.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
    jobs: List[Job] = []
    seen: Set[str] = set()

    city_name = city_display.split("(")[0].strip()

    def _parse_page(html: str) -> List[Job]:
        page_jobs = []
        for li in BeautifulSoup(html, "html.parser").select("li"):
            title_el = li.select_one(".base-search-card__title")
            comp_el  = li.select_one(".base-search-card__subtitle")
            loc_el   = li.select_one(".job-search-card__location")
            link_el  = li.select_one("a[href*='/jobs/view/']")
            if not title_el or not link_el:
                continue
            title = _text(title_el)
            if not matches_role(title, keywords):
                continue
            href = link_el.get("href", "").split("?")[0]
            page_jobs.append(Job(
                title=title, company=_text(comp_el),
                location=_text(loc_el) or city_name,
                description="", url=href, source="LinkedIn",
            ))
        return page_jobs

    def _fetch_one(role: str, start: int) -> List[Job]:
        try:
            resp = requests.get(
                base,
                params={"keywords": role, "location": city_name, "start": start},
                headers=_HEADERS, timeout=8,
            )
            resp.raise_for_status()
            return _parse_page(resp.text)
        except Exception as e:
            _p(f"[LinkedIn] Error ({role}, start={start}): {e}")
            return []

    # Build all page-fetch tasks and run in parallel
    page_tasks = [(r, s) for r in roles[:2] for s in range(0, min(limit, 20), 10)]
    with ThreadPoolExecutor(max_workers=len(page_tasks)) as ex:
        futures = [ex.submit(_fetch_one, r, s) for r, s in page_tasks]
        for f in as_completed(futures):
            for job in f.result():
                if job.url not in seen:
                    seen.add(job.url)
                    jobs.append(job)

    _p(f"[LinkedIn]       {len(jobs)} jobs")
    return _dedupe(jobs)


# ---------------------------------------------------------------------------
# Czech portal scrapers — ALL filter by role keywords on TITLE
# ---------------------------------------------------------------------------

def fetch_jobspin_jobs(roles: List[str], keywords: List[str], limit: int = 40) -> List[Job]:
    """
    Jobspin.cz: search is AJAX-based, not in static HTML.
    We scrape featured/recent jobs from the homepage and filter by role.
    All Jobspin jobs are Prague/Czech Republic focused.
    """
    if not _HAS_BS4:
        return []
    jobs: List[Job] = []
    seen: Set[str] = set()

    soup = _get_html("https://jobspin.cz/jobs/")
    if not soup:
        _p(f"[Jobspin.cz]     0 jobs")
        return []

    for a in soup.find_all("a", href=True):
        href = a.get("href", "")
        if "/job/" not in href:
            continue
        if not href.startswith("http"):
            href = "https://jobspin.cz" + href
        if href in seen:
            continue
        title = _text(a)
        if not title or len(title) < 4:
            continue
        if not matches_role(title, keywords):
            continue
        seen.add(href)
        jobs.append(Job(
            title=title, company="",
            location="Prague, Czech Republic",
            description="", url=href, source="Jobspin.cz",
        ))
        if len(jobs) >= limit:
            break

    _p(f"[Jobspin.cz]     {len(jobs)} jobs")
    return jobs


def fetch_expats_jobs(roles: List[str], keywords: List[str], limit: int = 40) -> List[Job]:
    """
    Expats.cz structure (verified 2024):
      article > div > h3 > a[href=/jobs/offer/slug]   ← title
      article > div > div.info > a:nth(2)              ← company (2nd <a> in .info)
      All jobs on Expats.cz are Prague-based.
    """
    if not _HAS_BS4:
        return []
    jobs: List[Job] = []
    seen: Set[str] = set()

    # Expats.cz ignores the keyword param server-side — one request returns all recent jobs
    soup = _get_html("https://www.expats.cz/jobs")
    if not soup:
        _p(f"[Expats.cz]      0 jobs")
        return []
    for article in soup.select("article")[:limit]:
            a = article.select_one('h3 a[href*="/jobs/offer/"]')
            if not a:
                continue
            title = _text(a)
            if not title or not matches_role(title, keywords):
                continue
            href = a.get("href", "")
            if not href.startswith("http"):
                href = "https://www.expats.cz" + href
            if href in seen:
                continue
            seen.add(href)
            # Company: second <a> in .info div (first is employment type)
            info_links = article.select(".info a")
            company = _text(info_links[1]) if len(info_links) >= 2 else ""
            jobs.append(Job(
                title=title, company=company,
                location="Prague, Czech Republic",
                description="", url=href, source="Expats.cz",
            ))

    _p(f"[Expats.cz]      {len(jobs)} jobs")
    return _dedupe(jobs)


def fetch_profesia_jobs(roles: List[str], keywords: List[str], limit: int = 40) -> List[Job]:
    if not _HAS_BS4:
        return []
    jobs: List[Job] = []
    seen: Set[str] = set()

    for role in roles[:2]:
        soup = _get_html(
            "https://www.profesia.cz/prace/Praha/",
            {"search_anywhere": role},
        )
        if not soup:
            continue
        cards = (
            soup.select("li.list-row") or soup.select("article.offer")
            or soup.select("div.offer-item") or soup.select("[class*='offer']")
        )
        for card in cards[:limit]:
            link = card.select_one("h2 a, h3 a, a.title, a[href*='/praca/'], a[href*='/prace/']")
            if not link:
                continue
            title = _text(link)
            if not title or not matches_role(title, keywords):   # ← ROLE FILTER
                continue
            href = link.get("href", "")
            if not href.startswith("http"):
                href = "https://www.profesia.cz" + href
            if href in seen:
                continue
            seen.add(href)
            company_el = card.select_one(".employer, .company, span[itemprop='name']")
            loc_el = card.select_one(".location, .city, [itemprop='addressLocality']")
            desc_el = card.select_one(".description, p.body")
            jobs.append(Job(
                title=title, company=_text(company_el),
                location=_text(loc_el) or "Praha",
                description=_text(desc_el)[:2000], url=href, source="Profesia.cz",
            ))

    _p(f"[Profesia.cz]    {len(jobs)} jobs")
    return _dedupe(jobs)


def fetch_jobscz_jobs(roles: List[str], keywords: List[str], limit: int = 40) -> List[Job]:
    if not _HAS_BS4:
        return []
    jobs: List[Job] = []
    seen: Set[str] = set()

    for role in roles[:2]:
        try:
            resp = requests.get(
                "https://www.jobs.cz/prace/",
                params=[("q[]", role), ("l[]", "Praha")],
                headers=_HEADERS, timeout=7,
            )
            resp.raise_for_status()
        except Exception as e:
            _p(f"[Jobs.cz] Error ({role}): {e}")
            continue

        soup = BeautifulSoup(resp.text, "html.parser")
        cards = (
            soup.select("article.SearchResultCard")
            or soup.select("li.search-result__item")
            or soup.select("[class*='SearchResult']")
            or soup.select("[class*='job-card']")
        )
        for card in cards[:limit]:
            link = card.select_one("a[href*='/prace/']") or card.select_one("h2 a, h3 a")
            if not link:
                continue
            title = _text(link)
            if not title or not matches_role(title, keywords):   # ← ROLE FILTER
                continue
            href = link.get("href", "")
            if not href.startswith("http"):
                href = "https://www.jobs.cz" + href
            if href in seen:
                continue
            seen.add(href)
            company_el = card.select_one("[class*='company'], [class*='employer'], [class*='Brand']")
            loc_el = card.select_one("[class*='location'], [class*='Location'], [class*='place']")
            desc_el = card.select_one("[class*='description'], [class*='Description'], p")
            jobs.append(Job(
                title=title, company=_text(company_el),
                location=_text(loc_el) or "Praha",
                description=_text(desc_el)[:2000], url=href, source="Jobs.cz",
            ))

    _p(f"[Jobs.cz]        {len(jobs)} jobs")
    return _dedupe(jobs)


def fetch_startupjobs_jobs(roles: List[str], keywords: List[str], limit: int = 30) -> List[Job]:
    if not _HAS_BS4:
        return []
    jobs: List[Job] = []
    seen: Set[str] = set()

    for role in roles[:2]:
        soup = _get_html(
            "https://www.startupjobs.cz/nabidky",
            {"q": role, "locality": "Praha"},
        )
        if not soup:
            continue
        cards = (
            soup.select("a.job-offer") or soup.select("article.offer")
            or soup.select("[class*='offer-card']") or soup.select("[class*='JobOffer']")
        )
        for card in cards[:limit]:
            link = card if card.name == "a" else card.select_one("a")
            if not link:
                continue
            href = link.get("href", "")
            if not href.startswith("http"):
                href = "https://www.startupjobs.cz" + href
            title_el = card.select_one("h2, h3, [class*='title'], [class*='Title']")
            title = _text(title_el) if title_el else _text(link)
            if not title or not matches_role(title, keywords):   # ← ROLE FILTER
                continue
            if href in seen:
                continue
            seen.add(href)
            company_el = card.select_one("[class*='company'], [class*='employer']")
            loc_el = card.select_one("[class*='location'], [class*='city']")
            desc_el = card.select_one("[class*='desc'], p")
            jobs.append(Job(
                title=title, company=_text(company_el),
                location=_text(loc_el) or "Praha",
                description=_text(desc_el)[:2000], url=href, source="StartupJobs.cz",
            ))

    _p(f"[StartupJobs.cz] {len(jobs)} jobs")
    return _dedupe(jobs)


# ---------------------------------------------------------------------------
# Remote / worldwide boards
# ---------------------------------------------------------------------------

def fetch_jobicy_jobs(roles: List[str], keywords: List[str], city: str = "", limit: int = 20) -> List[Job]:
    jobs: List[Job] = []
    seen: Set[str] = set()
    for role in roles[:2]:
        tag = f"{role} {city}".strip() if city else role
        try:
            resp = requests.get(
                "https://jobicy.com/api/v2/remote-jobs",
                params={"count": limit, "tag": tag},
                timeout=10,
            )
            resp.raise_for_status()
            for item in resp.json().get("jobs", []):
                url = item.get("jobExcerptLink") or item.get("url", "")
                if not url or url in seen:
                    continue
                title = item.get("jobTitle", "")
                if not matches_role(title, keywords):
                    continue
                seen.add(url)
                jobs.append(Job(
                    title=title, company=item.get("companyName", ""),
                    location=item.get("jobGeo", "Remote"),
                    description=_clean_html(item.get("jobExcerpt", ""))[:2000],
                    url=url, source="Jobicy", tags=item.get("jobType", []),
                ))
        except Exception as e:
            _p(f"[Jobicy] Error ({role}): {e}")
    return _dedupe(jobs)


def fetch_arbeitnow_jobs(roles: List[str], keywords: List[str], city: str = "", limit: int = 30) -> List[Job]:
    jobs: List[Job] = []
    for role in roles[:2]:
        q = f"{role} {city}".strip() if city else role
        try:
            resp = requests.get(
                "https://www.arbeitnow.com/api/job-board-api",
                params={"q": q}, timeout=10,
                headers={"Accept": "application/json"},
            )
            resp.raise_for_status()
            for item in resp.json().get("data", [])[:limit]:
                title = item.get("title", "")
                if not matches_role(title, keywords):
                    continue
                jobs.append(Job(
                    title=title, company=item.get("company_name", ""),
                    location=item.get("location", "Europe"),
                    description=_clean_html(item.get("description", ""))[:2000],
                    url=item.get("url", ""), source="ArbeitNow",
                    tags=item.get("tags", []),
                ))
        except Exception as e:
            _p(f"[ArbeitNow] Error ({role}): {e}")
    return _dedupe(jobs)


def fetch_weworkremotely_jobs(keywords: List[str], limit: int = 15) -> List[Job]:
    if not _HAS_FEEDPARSER:
        return []
    jobs: List[Job] = []
    seen: Set[str] = set()
    try:
        feed = feedparser.parse("https://weworkremotely.com/remote-jobs.rss")
        for entry in feed.entries:
            raw_title = entry.get("title", "")
            url = entry.get("link", "")
            if not url or url in seen:
                continue
            company, job_title = (raw_title.split(": ", 1) + [""])[:2] if ": " in raw_title else ("", raw_title)
            if not matches_role(job_title, keywords):
                continue
            seen.add(url)
            jobs.append(Job(
                title=job_title.strip(), company=company.strip(),
                location="Remote (Worldwide)",
                description=_clean_html(entry.get("summary", ""))[:2000],
                url=url, source="WeWorkRemotely",
            ))
            if len(jobs) >= limit:
                break
    except Exception as e:
        _p(f"[WWR] Error: {e}")
    return jobs


def fetch_remoteok_jobs(roles: List[str], keywords: List[str], limit: int = 20) -> List[Job]:
    jobs: List[Job] = []
    for role in roles[:2]:
        try:
            resp = requests.get(
                f"https://remoteok.com/api?tag={requests.utils.quote(role.replace(' ', '-'))}",
                timeout=12, headers={"User-Agent": "JobHuntAgent/2.0"},
            )
            resp.raise_for_status()
            for item in resp.json()[1:]:
                if not isinstance(item, dict):
                    continue
                title = item.get("position", "")
                if not matches_role(title, keywords):
                    continue
                slug = item.get("id", "")
                url = item.get("url") or f"https://remoteok.com/remote-jobs/{slug}"
                jobs.append(Job(
                    title=title, company=item.get("company", ""),
                    location=item.get("location") or "Remote",
                    description=_clean_html(item.get("description", ""))[:2000],
                    url=url, source="RemoteOK", tags=item.get("tags", []),
                ))
                if len(jobs) >= limit:
                    break
        except Exception as e:
            _p(f"[RemoteOK] Error ({role}): {e}")
    return _dedupe(jobs)


def fetch_remotive_jobs(roles: List[str], keywords: List[str], limit: int = 20) -> List[Job]:
    jobs: List[Job] = []
    seen: Set[str] = set()
    for role in roles[:2]:
        try:
            resp = requests.get(
                "https://remotive.com/api/remote-jobs",
                params={"search": role, "limit": limit}, timeout=10,
            )
            resp.raise_for_status()
            for item in resp.json().get("jobs", []):
                url = item.get("url", "")
                if not url or url in seen:
                    continue
                title = item.get("title", "")
                if not matches_role(title, keywords):
                    continue
                seen.add(url)
                jobs.append(Job(
                    title=title, company=item.get("company_name", ""),
                    location=item.get("candidate_required_location", "Remote"),
                    description=_clean_html(item.get("description", ""))[:2000],
                    url=url, source="Remotive", tags=item.get("tags", []),
                ))
        except Exception as e:
            _p(f"[Remotive] Error ({role}): {e}")
    return _dedupe(jobs)


# ---------------------------------------------------------------------------
# Main orchestrator
# ---------------------------------------------------------------------------

def fetch_all_jobs(
    search_term: str,
    related_roles: List[str] = None,
    location: str = "",
    limit_per_source: int = 20,
) -> List[Job]:
    """
    ALL scrapers run in parallel threads — total time = slowest single source, not sum of all.
    """
    roles = related_roles or [search_term]
    keywords = list(dict.fromkeys(kw for r in roles for kw in build_role_keywords(r)))

    city_display = location.strip()
    city_key = extract_city_key(city_display) if city_display else ""
    is_city_mode = bool(city_key)
    is_prague = city_key == "prague"

    _p(f"\n[Scraper] Roles: {roles[:4]}")
    _p(f"[Scraper] Keywords: {keywords[:6]}")
    mode = f"city={city_display}, no-remote" if is_city_mode else "worldwide"
    _p(f"[Scraper] Mode: {mode} | running all sources IN PARALLEL")

    # Build task list — each is (name, callable)
    tasks: dict = {}

    if is_city_mode:
        # LinkedIn works for all EU capitals via country subdomains
        # LinkedIn: fast, works for all EU capitals
        tasks["LinkedIn"] = lambda: fetch_linkedin_jobs(
            roles, keywords, city_key=city_key, city_display=city_display, limit=limit_per_source
        )
        # Expats.cz: Prague-focused English multilingual jobs (1 fast request)
        if is_prague:
            tasks["Expats.cz"] = lambda: fetch_expats_jobs(roles, keywords, limit=limit_per_source)
        # Jobspin excluded: 17s page load, returns no search-filtered results
        tasks["ArbeitNow"] = lambda: fetch_arbeitnow_jobs(roles, keywords, city=city_key, limit=limit_per_source)
        tasks["Jobicy"]    = lambda: fetch_jobicy_jobs(roles, keywords, city=city_key, limit=limit_per_source)
    else:
        tasks["Jobicy"]    = lambda: fetch_jobicy_jobs(roles, keywords, limit=limit_per_source)
        tasks["Remotive"]  = lambda: fetch_remotive_jobs(roles, keywords, limit=limit_per_source)
        tasks["ArbeitNow"] = lambda: fetch_arbeitnow_jobs(roles, keywords, limit=30)
        tasks["WWR"]       = lambda: fetch_weworkremotely_jobs(keywords, limit=15)
        tasks["RemoteOK"]  = lambda: fetch_remoteok_jobs(roles[:2], keywords, limit=15)

    # Run all in parallel
    results: dict = {name: [] for name in tasks}
    with ThreadPoolExecutor(max_workers=len(tasks)) as ex:
        future_map = {ex.submit(fn): name for name, fn in tasks.items()}
        for future in as_completed(future_map):
            name = future_map[future]
            try:
                results[name] = future.result()
                _p(f"  [done] {name}: {len(results[name])} jobs")
            except Exception as e:
                _p(f"  [fail] {name}: {e}")

    all_jobs: List[Job] = []
    counts: dict = {}
    for name, jobs in results.items():
        all_jobs += jobs
        counts[name] = len(jobs)

    if is_city_mode:
        before = len(all_jobs)
        all_jobs = [j for j in all_jobs
                    if is_city_match(j.location, city_display) or _is_local_source(j.source)]
        dropped = before - len(all_jobs)
        if dropped:
            _p(f"[Scraper] Dropped {dropped} wrong-city/remote jobs")

    all_jobs = _dedupe(all_jobs)
    summary = ", ".join(f"{k}: {v}" for k, v in counts.items() if v > 0)
    _p(f"[Scraper] {len(all_jobs)} unique jobs | {summary}")
    return all_jobs


def _is_local_source(source: str) -> bool:
    """Sources that always post city-specific (not remote) jobs."""
    return source in {"Jobspin.cz", "Expats.cz", "LinkedIn"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _clean_html(html: str) -> str:
    text = re.sub(r"<[^>]+>", " ", html)
    for entity, char in [
        ("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"),
        ("&gt;", ">"), ("&#39;", "'"), ("&quot;", '"'),
    ]:
        text = text.replace(entity, char)
    return re.sub(r"\s{2,}", " ", text).strip()


def _dedupe(jobs: List[Job]) -> List[Job]:
    seen: Set[str] = set()
    unique: List[Job] = []
    for j in jobs:
        key = j.url or f"{j.company}|{j.title}"
        if key not in seen:
            seen.add(key)
            unique.append(j)
    return unique


if __name__ == "__main__":
    import sys
    term = sys.argv[1] if len(sys.argv) > 1 else "ui/ux designer"
    loc  = sys.argv[2] if len(sys.argv) > 2 else "Prague (Czech Republic)"
    jobs = fetch_all_jobs(term, location=loc)
    for j in jobs[:10]:
        _p(f"\n[{j.source}] {j.title} @ {j.company} — {j.location}")
        _p(f"  URL: {j.url}")
