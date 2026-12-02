"""
LinkedIn Jobs Adapter.
Collects LinkedIn job listings and public #Hiring / #RemoteJobs announcements
through permitted, supported methods without unauthorized scraping or bypassing
anti-bot protections.

Supported Discovery Methods:
1. Permitted Search APIs (discover LinkedIn job postings & public hashtag posts):
   - Google Custom Search JSON API (`GOOGLE_CSE_API_KEY` + `GOOGLE_CSE_CX`)
   - Serper.dev Google Search API (`SERPER_API_KEY`)
   - Brave Search API (`BRAVE_SEARCH_API_KEY`)
   Queries target `linkedin.com/jobs/view` and `linkedin.com/posts` using job
   titles, keywords, and hashtags (`#Hiring`, `#RemoteJobs`, `#UIUX`,
   `#FrontendJobs`, `#WordPress`, `#DigitalMarketing`) restricted to the last
   24 hours.
2. Configured RSS / Atom / Google Alerts Feeds:
   - `linkedin_feed_urls` in `sources_config.yaml` or `LINKEDIN_FEED_URLS`
     (comma-separated environment variable).
3. Gmail LinkedIn Job Alert Integration (preserved):
   - Official LinkedIn Job Alert emails (`jobalerts-noreply@linkedin.com`)
     continue to be processed by `EmailAlertsAdapter`.

Compliance & Constraints:
- Direct unauthenticated crawling of `linkedin.com/jobs/search` or `/feed` is
  not performed (blocked by HTTP 429 / anti-bot WAF and disallowed by ToS).
- Official LinkedIn Jobs APIs require commercial Talent Solutions partnership.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

from backend.adapters.base import BaseAdapter
from backend.core.http_client import get_json
from backend.core.matcher import detect_remote_type, evaluate_ethiopia_eligibility
from backend.core.models import JobListing
from backend.core.time_utils import parse_utc_timestamp
from backend.core.url_utils import clean_job_url, is_valid_job_url, resolve_job_urls

logger = logging.getLogger(__name__)

GOOGLE_CSE_URL = "https://www.googleapis.com/customsearch/v1"
SERPER_SEARCH_URL = "https://google.serper.dev/search"
BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"

DEFAULT_LINKEDIN_QUERIES = [
    'site:linkedin.com/jobs/view ("UI/UX Designer" OR "Product Designer" OR "Frontend Developer" OR "React Developer") ("Remote" OR "Worldwide" OR "Ethiopia" OR "Africa")',
    'site:linkedin.com/jobs/view ("WordPress Developer" OR "Web Designer" OR "Digital Marketing" OR "SEO Specialist") ("Remote" OR "Worldwide" OR "Ethiopia" OR "Africa")',
    'site:linkedin.com/posts (#Hiring OR #RemoteJobs) (#UIUX OR #FrontendJobs OR "UI/UX" OR "Frontend" OR "Product Designer") ("Remote" OR "Worldwide" OR "Ethiopia" OR "Africa")',
]

_LINKEDIN_JOB_ID_RE = re.compile(r"/(?:comm/)?jobs/view/(?:[^/?#]*-)?(\d+)")
_LINKEDIN_CURRENT_JOB_ID_RE = re.compile(r"[?&]currentJobId=(\d+)")
_LINKEDIN_ACTIVITY_ID_RE = re.compile(r"(?:activity|ugcPost)-(\d+)")
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"')]+", re.IGNORECASE)
_AT_COMPANY_RE = re.compile(r"^(.+?)\s+(?:at|@)\s+([^|•·—–-]+?)(?:\s*[|•·—–-].*)?$")
_HIRING_TITLE_RE = re.compile(
    r"^(.+?)\s+(?:is\s+)?hiring(?:\s+(?:a|an))?\s+(.+?)(?:\s+in\s+([^|•·—–]+))?$",
    re.IGNORECASE,
)
_POSTED_ON_LI_RE = re.compile(r"^(.+?)\s+posted on linkedin\s*[:\-–—]?\s*(.*)$", re.IGNORECASE)
_LOCATION_HINT_RE = re.compile(
    r"(?:location|based in|remote\s*[-–—]\s*)\s*[:\-]?\s*([A-Za-z0-9 ,./()-]{2,50})",
    re.IGNORECASE,
)
_TRACKING_QUERY_PARAMS = {
    "trk", "trkinfo", "refid", "trackingid", "midtoken", "midsig", "lipi",
    "licu", "eBP", "otpToken", "originalSubdomain",
}


def _canonicalize_linkedin_url(raw_url: str) -> str:
    """Clean tracking parameters from a LinkedIn URL while preserving job/post identity."""
    cleaned = clean_job_url(raw_url)
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    host = parsed.netloc.lower()
    if "linkedin.com" not in host:
        return cleaned

    kept_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query)
        if not k.lower().startswith("utm_") and k not in _TRACKING_QUERY_PARAMS
    ]
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", urlencode(kept_params), ""))


def _extract_stable_job_id(url: str) -> str:
    """Extract a deterministic LinkedIn job or post ID for deduplication."""
    for pattern in (_LINKEDIN_JOB_ID_RE, _LINKEDIN_CURRENT_JOB_ID_RE):
        m = pattern.search(url)
        if m:
            return f"li_{m.group(1)}"

    m_act = _LINKEDIN_ACTIVITY_ID_RE.search(url)
    if m_act:
        return f"li_post_{m_act.group(1)}"

    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    return f"li_{digest}"


def _is_linkedin_listing_url(url: str) -> bool:
    """Allow specific LinkedIn job detail views and public job posts, rejecting search/browse pages."""
    if not is_valid_job_url(url):
        return False
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if "linkedin.com" not in host:
        return True
    path = parsed.path.lower()
    return any(seg in path for seg in ("/jobs/view/", "/comm/jobs/view/", "/posts/", "/pulse/"))


def _extract_external_apply_url(text_or_html: str, extra_links: Optional[list[str]] = None) -> str:
    """Find a direct external employer/ATS application URL if present in feed/post content."""
    candidates: list[str] = list(extra_links or [])

    if "<" in text_or_html and ">" in text_or_html:
        soup = BeautifulSoup(text_or_html, "html.parser")
        for a in soup.find_all("a", href=True):
            candidates.append(str(a["href"]))

    for match in _URL_IN_TEXT_RE.findall(text_or_html or ""):
        candidates.append(match.rstrip(".,;:!?"))

    for cand in candidates:
        cleaned = clean_job_url(cand)
        if not cleaned:
            continue
        host = urlparse(cleaned).netloc.lower()
        if "linkedin.com" in host or "lnkd.in" in host:
            continue
        if is_valid_job_url(cleaned):
            return cleaned
    return ""


def _parse_title_company_location(raw_title: str, default_company: str = "") -> tuple[str, str, str]:
    """Extract clean job title, company name, and optional location hint from LinkedIn titles."""
    title = re.sub(r"\s*[|–-]\s*LinkedIn\s*$", "", (raw_title or "").strip(), flags=re.IGNORECASE).strip()
    company = (default_company or "").strip()
    location = ""

    m_posted = _POSTED_ON_LI_RE.match(title)
    if m_posted:
        company = company or m_posted.group(1).strip()
        remainder = m_posted.group(2).strip()
        if remainder:
            title = remainder

    m_hiring = _HIRING_TITLE_RE.match(title)
    if m_hiring:
        company = company or m_hiring.group(1).strip()
        title = m_hiring.group(2).strip()
        if m_hiring.group(3):
            location = m_hiring.group(3).strip()
        return title, company or "LinkedIn Employer", location

    m_at = _AT_COMPANY_RE.match(title)
    if m_at:
        title = m_at.group(1).strip()
        company = company or m_at.group(2).strip()

    return title, company or "LinkedIn Employer", location


class LinkedInAdapter(BaseAdapter):
    """
    Adapter for LinkedIn Jobs & public #Hiring / #RemoteJobs announcements.
    Combines:
    - Permitted external search APIs (Google CSE, Serper, Brave Search) when configured.
    - User-configured RSS/Atom/Google Alerts feeds (`linkedin_feed_urls` / `LINKEDIN_FEED_URLS`).
    - Compatible coexistence with Gmail LinkedIn Job Alert ingestion (`EmailAlertsAdapter`).
    """
    SOURCE_ID = "linkedin"
    DISPLAY_NAME = "LinkedIn Jobs"
    ENABLED = True

    def __init__(self, config: Optional[dict] = None):
        super().__init__(config)
        cfg_feeds = list(self.config.get("linkedin_feed_urls", []) or [])
        env_feeds = [
            u.strip() for u in os.environ.get("LINKEDIN_FEED_URLS", "").split(",") if u.strip()
        ]
        self._feed_urls: list[str] = list(dict.fromkeys(cfg_feeds + env_feeds))

        self._queries: list[str] = list(
            self.config.get("linkedin_search_queries", DEFAULT_LINKEDIN_QUERIES)
        )
        self._google_api_key = (
            self.config.get("google_cse_api_key")
            or os.environ.get("GOOGLE_CSE_API_KEY", "")
        ).strip()
        self._google_cx = (
            self.config.get("google_cse_cx")
            or os.environ.get("GOOGLE_CSE_CX", "")
        ).strip()
        self._serper_api_key = (
            self.config.get("serper_api_key")
            or os.environ.get("SERPER_API_KEY", "")
        ).strip()
        self._brave_api_key = (
            self.config.get("brave_search_api_key")
            or os.environ.get("BRAVE_SEARCH_API_KEY", "")
        ).strip()

    @property
    def _has_search_api(self) -> bool:
        return bool(
            (self._google_api_key and self._google_cx)
            or self._serper_api_key
            or self._brave_api_key
        )

    def fetch(self) -> list[JobListing]:
        listings: list[JobListing] = []
        seen_ids: set[str] = set()

        def _add_job(job: Optional[JobListing]) -> None:
            if job and job.source_id not in seen_ids:
                seen_ids.add(job.source_id)
                listings.append(job)

        # 1. Permitted external search APIs for LinkedIn jobs & #Hiring / #RemoteJobs posts
        if self._google_api_key and self._google_cx:
            for job in self._fetch_google_cse():
                _add_job(job)

        if self._serper_api_key:
            for job in self._fetch_serper():
                _add_job(job)

        if self._brave_api_key:
            for job in self._fetch_brave():
                _add_job(job)

        # 2. Configured RSS / Atom / Google Alerts feeds
        if self._feed_urls:
            for job in self._fetch_from_feeds():
                _add_job(job)

        if listings or self._has_search_api or self._feed_urls:
            self.logger.info("LinkedIn: collected %d unique listings", len(listings))
            return listings

        # 3. Preserve existing Gmail LinkedIn Job Alerts integration without duplicate scanning
        from backend.core.config import get_config
        app_config = get_config()
        if app_config.has_gmail:
            self.logger.info(
                "LinkedIn: Collecting LinkedIn Job Alerts via configured Gmail sync (EmailAlertsAdapter)"
            )
            return []

        self.logger.info(
            "LinkedIn: Direct scraping is blocked by LinkedIn anti-bot protections and ToS. "
            "Configure Gmail alerts (GMAIL_CREDENTIALS_JSON), feed URLs (LINKEDIN_FEED_URLS / "
            "linkedin_feed_urls), or a permitted search API (GOOGLE_CSE_API_KEY+GOOGLE_CSE_CX, "
            "SERPER_API_KEY, or BRAVE_SEARCH_API_KEY) to enable LinkedIn job discovery."
        )
        return []

    def _fetch_google_cse(self) -> list[JobListing]:
        results: list[JobListing] = []
        for query in self._queries:
            try:
                data = get_json(
                    GOOGLE_CSE_URL,
                    params={
                        "key": self._google_api_key,
                        "cx": self._google_cx,
                        "q": query,
                        "dateRestrict": "d1",
                        "num": 10,
                    },
                    timeout=20,
                    check_robots=False,
                    use_cache=True,
                )
                for item in (data.get("items") or []):
                    metatags = ((item.get("pagemap") or {}).get("metatags") or [{}])[0]
                    raw_date = (
                        metatags.get("article:published_time")
                        or metatags.get("og:updated_time")
                        or metatags.get("datepublished")
                    )
                    job = self._normalize_search_item(
                        title=item.get("title", ""),
                        link=item.get("link", ""),
                        snippet=item.get("snippet", ""),
                        raw_date=raw_date,
                        author=metatags.get("author", ""),
                    )
                    if job:
                        results.append(job)
            except Exception as exc:
                self.logger.warning("LinkedIn Google CSE query failed: %s", exc)
        return results

    def _fetch_serper(self) -> list[JobListing]:
        results: list[JobListing] = []
        headers = {
            "X-API-KEY": self._serper_api_key,
            "Content-Type": "application/json",
        }
        for query in self._queries:
            try:
                resp = requests.post(
                    SERPER_SEARCH_URL,
                    headers=headers,
                    json={"q": query, "tbs": "qdr:d", "num": 10},
                    timeout=20,
                )
                resp.raise_for_status()
                data = resp.json() if isinstance(resp.json(), dict) else {}
                for item in (data.get("organic") or []):
                    job = self._normalize_search_item(
                        title=item.get("title", ""),
                        link=item.get("link", ""),
                        snippet=item.get("snippet", ""),
                        raw_date=item.get("date"),
                    )
                    if job:
                        results.append(job)
            except Exception as exc:
                self.logger.warning("LinkedIn Serper query failed: %s", exc)
        return results

    def _fetch_brave(self) -> list[JobListing]:
        results: list[JobListing] = []
        headers = {
            "Accept": "application/json",
            "X-Subscription-Token": self._brave_api_key,
        }
        for query in self._queries:
            try:
                data = get_json(
                    BRAVE_SEARCH_URL,
                    headers=headers,
                    params={"q": query, "freshness": "pd", "count": 10},
                    timeout=20,
                    check_robots=False,
                    use_cache=True,
                )
                web_results = ((data.get("web") or {}).get("results") or [])
                for item in web_results:
                    job = self._normalize_search_item(
                        title=item.get("title", ""),
                        link=item.get("url", ""),
                        snippet=item.get("description", ""),
                        raw_date=item.get("page_age") or item.get("age"),
                    )
                    if job:
                        results.append(job)
            except Exception as exc:
                self.logger.warning("LinkedIn Brave Search query failed: %s", exc)
        return results

    def _fetch_from_feeds(self) -> list[JobListing]:
        import feedparser
        listings: list[JobListing] = []
        for url in self._feed_urls:
            try:
                feed = feedparser.parse(url)
                for entry in getattr(feed, "entries", []):
                    job = self._normalize_entry(entry)
                    if job:
                        listings.append(job)
            except Exception as exc:
                self.logger.warning("LinkedIn feed parse failed for %s: %s", url, exc)
        return listings

    def _normalize_search_item(
        self,
        title: str,
        link: str,
        snippet: str,
        raw_date: Any = None,
        author: str = "",
    ) -> Optional[JobListing]:
        return self._build_listing(
            raw_title=title,
            raw_link=link,
            raw_description=snippet,
            raw_date=raw_date,
            default_company=author,
        )

    def _normalize_entry(self, entry: dict) -> Optional[JobListing]:
        extra_links = [
            str(lnk.get("href"))
            for lnk in (entry.get("links") or [])
            if isinstance(lnk, dict) and lnk.get("href")
        ]
        return self._build_listing(
            raw_title=entry.get("title") or "",
            raw_link=entry.get("link") or "",
            raw_description=entry.get("summary") or entry.get("description") or "",
            raw_date=entry.get("published") or entry.get("updated"),
            default_company=entry.get("author") or "",
            explicit_location=entry.get("location") or "",
            extra_links=extra_links,
        )

    def _build_listing(
        self,
        raw_title: str,
        raw_link: str,
        raw_description: str,
        raw_date: Any = None,
        default_company: str = "",
        explicit_location: str = "",
        extra_links: Optional[list[str]] = None,
    ) -> Optional[JobListing]:
        canonical_link = _canonicalize_linkedin_url(raw_link)
        if not canonical_link or not _is_linkedin_listing_url(canonical_link):
            return None

        title, company, title_loc = _parse_title_company_location(raw_title, default_company)
        if not title:
            return None

        desc_html = str(raw_description or "")
        desc_text = (
            BeautifulSoup(desc_html, "html.parser").get_text(" ", strip=True)
            if "<" in desc_html and ">" in desc_html
            else desc_html.strip()
        )

        external_apply = _extract_external_apply_url(desc_html, extra_links=extra_links)
        primary_url, valid_apply, valid_detail = resolve_job_urls(
            apply_url=external_apply,
            detail_url=canonical_link,
            fallback_url=canonical_link,
        )
        if not is_valid_job_url(primary_url):
            return None

        location = (explicit_location or title_loc).strip()
        if not location:
            loc_match = _LOCATION_HINT_RE.search(desc_text)
            if loc_match:
                location = loc_match.group(1).strip(" .,-")

        posted_at, raw_ts_str, reliable = parse_utc_timestamp(raw_date)
        combined = f"{title} {desc_text} {location}".strip()
        remote_type = detect_remote_type(combined, location)

        job = JobListing(
            source=self.SOURCE_ID,
            source_name=self.DISPLAY_NAME,
            source_id=_extract_stable_job_id(canonical_link),
            url=primary_url,
            source_job_url=valid_detail or canonical_link,
            apply_url=valid_apply or canonical_link,
            title=title,
            company=company,
            location=location,
            work_location=location,
            description=desc_text[:5000],
            posted_at=posted_at,
            source_timestamp_raw=raw_ts_str,
            timestamp_reliable=reliable,
            remote_type=remote_type,
        )
        eligibility, ethiopia_eligible, eligibility_reason = evaluate_ethiopia_eligibility(
            job, combined_text=combined
        )
        job.eligibility = eligibility
        job.ethiopia_eligible = ethiopia_eligible
        job.eligibility_reason = eligibility_reason
        return job
