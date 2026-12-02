"""
MMCY Tech Careers Adapter.
Fetches jobs from MMCY Tech's careers platform (https://careers.mmcytech.com).
MMCY Tech has operations based in Addis Ababa, Ethiopia, making these opportunities
directly available to applicants in Ethiopia.
"""
from __future__ import annotations

import logging
from bs4 import BeautifulSoup
from typing import Optional

from backend.adapters.base import BaseAdapter
from backend.core.http_client import get_json
from backend.core.models import EligibilityType, JobListing, RemoteType
from backend.core.time_utils import parse_utc_timestamp
from backend.core.url_utils import is_valid_job_url

logger = logging.getLogger(__name__)

LIST_API_URL = "https://careers.mmcytech.com/api/jobs"
DETAIL_API_URL = "https://careers.mmcytech.com/api/jobs/job-detail"
BASE_CAREERS_URL = "https://careers.mmcytech.com"


class MMCYTechAdapter(BaseAdapter):
    """
    Adapter for MMCY Tech (careers.mmcytech.com).
    Retrieves official open jobs using the public /api/jobs and /api/jobs/job-detail endpoints.
    """
    SOURCE_ID = "mmcy_tech"
    DISPLAY_NAME = "MMCY Tech"
    ENABLED = True

    def __init__(self, config: Optional[dict] = None):
        super().__init__(config)
        self._page_size = int(self.config.get("mmcy_page_size", 50))
        self._max_jobs = int(self.config.get("mmcy_max_jobs", 30))

    def fetch(self) -> list[JobListing]:
        listings: list[JobListing] = []
        data = get_json(
            LIST_API_URL,
            params={"pageSize": self._page_size, "offset": 0},
            timeout=25,
            use_cache=True,
        )
        if not isinstance(data, dict) or "list" not in data or not isinstance(data.get("list"), list):
            raise ValueError("MMCY Tech API returned malformed payload")

        raw_list = data["list"]
        if not raw_list:
            self.logger.info("MMCY Tech: no listings returned from API")
            return []

        for item in raw_list[:self._max_jobs]:
            if not isinstance(item, dict):
                continue
            job_id = str(item.get("id") or "").strip()
            if not job_id:
                continue

            # Skip non-open jobs
            status = str(item.get("jobStatus") or "").strip().lower()
            if status and status != "open":
                continue

            # Fetch detailed job data
            detail = {}
            try:
                detail_res = get_json(
                    DETAIL_API_URL,
                    params={"id": job_id},
                    timeout=15,
                    use_cache=True,
                )
                if isinstance(detail_res, dict) and detail_res.get("id"):
                    detail = detail_res
            except Exception as d_exc:
                self.logger.debug("MMCY Tech: detail fetch failed for %s: %s", job_id, d_exc)

            job = self._normalize(item, detail)
            if job:
                listings.append(job)

        self.logger.info("MMCY Tech: collected %d listings", len(listings))
        return listings

    def _normalize(self, item: dict, detail: Optional[dict] = None) -> Optional[JobListing]:
        detail = detail or {}
        title = (detail.get("name") or item.get("name") or "").strip()
        if not title:
            return None

        job_id = str(item.get("id") or detail.get("id") or "").strip()
        if not job_id:
            return None

        company = "MMCY Tech"
        raw_loc = (detail.get("location") or item.get("location") or "Addis Ababa").strip()
        location = f"{raw_loc}, Ethiopia" if "ethiopia" not in raw_loc.lower() else raw_loc
        work_location = "Addis Ababa, Ethiopia"

        page_url = f"{BASE_CAREERS_URL}/jobs/{job_id}"
        if not is_valid_job_url(page_url):
            return None

        # Timestamps: detail["createdAt"] is a UTC timestamp ("YYYY-MM-DD HH:MM:SS").
        # dateOpened is date-only (ambiguous/unreliable), and endDate is a closing deadline.
        raw_created = detail.get("createdAt")
        if raw_created:
            posted_at, raw_ts_str, reliable = parse_utc_timestamp(
                raw_created, assume_utc_if_naive=True
            )
        else:
            posted_at, raw_ts_str, reliable = parse_utc_timestamp(detail.get("dateOpened"))

        summary = (detail.get("summary") or item.get("summary") or "").strip()
        job_desc_html = str(detail.get("jobDescription") or "")
        clean_desc = BeautifulSoup(job_desc_html, "html.parser").get_text(" ", strip=True) if job_desc_html else ""
        category = detail.get("category") or item.get("category") or ""

        desc_parts = []
        if category:
            desc_parts.append(f"Category: {category}")
        if summary:
            desc_parts.append(summary)
        if clean_desc:
            desc_parts.append(clean_desc)
        full_description = "\n\n".join(desc_parts)[:5000]

        # Remote / on-site determination
        desc_lower = full_description.lower()
        if "remote" in desc_lower:
            remote_type = RemoteType.RESTRICTED  # within Ethiopia
        elif "hybrid" in desc_lower:
            remote_type = RemoteType.HYBRID
        else:
            remote_type = RemoteType.ONSITE

        # MMCY Tech is based in Addis Ababa, Ethiopia -> directly Ethiopia eligible
        eligibility = EligibilityType.ETHIOPIA
        ethiopia_eligible = True
        eligibility_reason = "Based in Addis Ababa, Ethiopia — directly open to Ethiopian applicants"

        job_type = str(detail.get("jobType") or item.get("jobType") or "Full Time")

        return JobListing(
            source=self.SOURCE_ID,
            source_name=self.DISPLAY_NAME,
            source_id=f"mmcy_{job_id}",
            url=page_url,
            source_job_url=page_url,
            apply_url=page_url,
            title=title,
            company=company,
            location=location,
            work_location=work_location,
            description=full_description,
            posted_at=posted_at,
            source_timestamp_raw=raw_ts_str,
            timestamp_reliable=reliable,
            remote_type=remote_type,
            eligibility=eligibility,
            ethiopia_eligible=ethiopia_eligible,
            eligibility_reason=eligibility_reason,
            employment_type=job_type,
        )
