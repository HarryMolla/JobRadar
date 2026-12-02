"""
Jooble Job Search Adapter.
Uses Jooble's official public API (https://jooble.org/api/about).
Authentication requires a free Jooble API key configured via JOOBLE_API_KEY.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Optional
from bs4 import BeautifulSoup

from backend.adapters.base import BaseAdapter
from backend.core.http_client import post_json
from backend.core.models import EligibilityType, JobListing, RemoteType
from backend.core.time_utils import parse_utc_timestamp
from backend.core.url_utils import is_valid_job_url

logger = logging.getLogger(__name__)

JOOBLE_API_BASE = "https://jooble.org/api"
DEFAULT_QUERIES = [
    ("Frontend Developer", "Remote"),
    ("UI UX Designer", "Remote"),
    ("WordPress Developer", "Remote"),
    ("Software Engineer", "Ethiopia"),
]


class JoobleAdapter(BaseAdapter):
    """
    Jooble official API adapter.
    Sends POST requests to https://jooble.org/api/{api_key} with keyword/location payloads.
    Requires JOOBLE_API_KEY environment variable / GitHub Secrets.
    """
    SOURCE_ID = "jooble"
    DISPLAY_NAME = "Jooble"
    ENABLED = True

    def __init__(self, config: Optional[dict] = None):
        super().__init__(config)
        self._api_key = (
            self.config.get("jooble_api_key")
            or os.environ.get("JOOBLE_API_KEY", "")
        ).strip()
        self._queries = self.config.get("jooble_queries", DEFAULT_QUERIES)

    def fetch(self) -> list[JobListing]:
        if not self._api_key:
            self.logger.info(
                "Jooble API key not configured (set JOOBLE_API_KEY in environment or GitHub Secrets) — skipping Jooble"
            )
            return []

        all_jobs: list[JobListing] = []
        seen_ids: set[str] = set()

        url = f"{JOOBLE_API_BASE}/{self._api_key}"

        for query_item in self._queries:
            if isinstance(query_item, (list, tuple)) and len(query_item) >= 2:
                keywords, location = query_item[0], query_item[1]
            elif isinstance(query_item, str):
                keywords, location = query_item, "Remote"
            else:
                continue

            try:
                payload = {
                    "keywords": keywords,
                    "location": location,
                    "page": 1,
                }
                data = post_json(
                    url,
                    json_body=payload,
                    timeout=25,
                    use_cache=True,
                )
                if not isinstance(data, dict):
                    continue

                raw_jobs = data.get("jobs") or []
                for item in raw_jobs:
                    if not isinstance(item, dict):
                        continue
                    job = self._normalize(item)
                    if job and job.source_id not in seen_ids:
                        seen_ids.add(job.source_id)
                        all_jobs.append(job)

            except Exception as exc:
                self.logger.warning("Jooble query failed for '%s' in '%s': %s", keywords, location, exc)

        self.logger.info("Jooble: collected %d unique jobs", len(all_jobs))
        return all_jobs

    def _normalize(self, item: dict) -> Optional[JobListing]:
        title = (item.get("title") or "").strip()
        company = (item.get("company") or "").strip() or "Company via Jooble"
        if not title:
            return None

        job_id = str(item.get("id") or "").strip()
        link = (item.get("link") or "").strip()
        if not is_valid_job_url(link):
            return None

        source_id = f"jooble_{job_id}" if job_id else f"jooble_{abs(hash(link))}"

        raw_snippet = item.get("snippet") or ""
        snippet_text = BeautifulSoup(raw_snippet, "html.parser").get_text(" ", strip=True) if raw_snippet else ""

        location = (item.get("location") or "Remote").strip()
        loc_lower = location.lower()
        snippet_lower = snippet_text.lower()
        title_lower = title.lower()
        combined_text = f"{title_lower} {snippet_lower} {loc_lower}"

        # Jooble API returns UTC-aligned ISO/.NET timestamps in `updated` (e.g. "2026-11-20T09:00:00.0000000").
        # Date-only strings and relative phrases remain rejected as unreliable by parse_utc_timestamp.
        raw_updated = item.get("updated")
        posted_at, raw_ts_str, reliable = parse_utc_timestamp(
            raw_updated, assume_utc_if_naive=True
        )

        # Remote type and eligibility evaluation
        if "ethiopia" in loc_lower or "addis ababa" in loc_lower:
            remote_type = RemoteType.ONSITE
            eligibility = EligibilityType.ETHIOPIA
            ethiopia_eligible = True
            eligibility_reason = "Job located in Ethiopia"
        elif "worldwide" in loc_lower or "anywhere" in loc_lower or "worldwide" in snippet_lower:
            remote_type = RemoteType.WORLDWIDE
            eligibility = EligibilityType.WORLDWIDE
            ethiopia_eligible = True
            eligibility_reason = "Worldwide remote position"
        elif "remote" in loc_lower or "remote" in title_lower:
            # Check country exclusions
            if any(k in combined_text for k in ("us only", "usa only", "uk only", "canada only", "eu only")):
                remote_type = RemoteType.RESTRICTED
                eligibility = EligibilityType.RESTRICTED
                ethiopia_eligible = False
                eligibility_reason = "Remote restricted to countries outside Ethiopia"
            else:
                remote_type = RemoteType.RESTRICTED
                eligibility = EligibilityType.UNKNOWN
                ethiopia_eligible = False
                eligibility_reason = "Remote eligibility not confirmed worldwide"
        elif "hybrid" in loc_lower or "hybrid" in combined_text:
            remote_type = RemoteType.HYBRID
            eligibility = EligibilityType.RESTRICTED
            ethiopia_eligible = False
            eligibility_reason = f"Hybrid in {location} without relocation"
        else:
            remote_type = RemoteType.ONSITE
            eligibility = EligibilityType.RESTRICTED
            ethiopia_eligible = False
            eligibility_reason = f"Onsite in {location}"

        # Salary parsing
        salary_str = item.get("salary") or ""

        return JobListing(
            source=self.SOURCE_ID,
            source_name=self.DISPLAY_NAME,
            source_id=source_id,
            url=link,
            source_job_url=link,
            apply_url=link,
            title=title,
            company=company,
            location=location,
            work_location=location,
            description=snippet_text,
            posted_at=posted_at,
            source_timestamp_raw=raw_ts_str,
            timestamp_reliable=reliable,
            remote_type=remote_type,
            eligibility=eligibility,
            ethiopia_eligible=ethiopia_eligible,
            eligibility_reason=eligibility_reason,
            salary_currency="USD" if "$" in salary_str else "",
        )
