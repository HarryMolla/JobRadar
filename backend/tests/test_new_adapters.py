"""
Unit tests for MMCY Tech, Jooble, and LinkedIn adapters.
Tests:
- MMCY Tech adapter fetching and normalizing real/mocked API responses.
- MMCY Tech direct job and application URLs.
- Jooble adapter fetching and normalizing official API responses.
- Jooble handling missing API key gracefully without errors.
- LinkedIn adapter compliance and feed/alert processing.
- Error handling across network failures.
"""
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
import pytest

from backend.adapters.mmcy_tech import MMCYTechAdapter
from backend.adapters.jooble import JoobleAdapter
from backend.adapters.linkedin import LinkedInAdapter
from backend.adapters.registry import ALL_ADAPTERS
from backend.core.models import EligibilityType, RemoteType


class TestAdapterRegistration:
    def test_new_adapters_registered(self):
        assert MMCYTechAdapter in ALL_ADAPTERS
        assert JoobleAdapter in ALL_ADAPTERS
        assert LinkedInAdapter in ALL_ADAPTERS


class TestMMCYTechAdapter:
    SAMPLE_LIST_RESPONSE = {
        "total": 2,
        "list": [
            {
                "id": "6afaa47ae558ec1c3",
                "name": "Senior Full Stack Developer",
                "jobStatus": "Open",
                "jobType": "Full Time",
                "location": "Addis Ababa",
                "category": "Information Technology",
                "summary": "Building cross-platform mobile features and Laravel backend.",
                "endDate": "2026-12-16",
            },
            {
                "id": "closed_001",
                "name": "Closed Role",
                "jobStatus": "Closed",
                "jobType": "Full Time",
                "location": "Addis Ababa",
            },
        ],
    }

    SAMPLE_DETAIL_RESPONSE = {
        "id": "6afaa47ae558ec1c3",
        "name": "Senior Full Stack Developer",
        "category": "Information Technology",
        "location": "Addis Ababa",
        "jobDescription": "<p>Build high-performance applications with Flutter, Laravel, and Next.js.</p>",
        "createdAt": "2026-11-20 08:30:00",
        "dateOpened": "2026-11-20",
        "jobType": "Full Time",
        "jobStatus": "Open",
        "summary": "Building cross-platform mobile features and Laravel backend.",
    }

    @patch("backend.adapters.mmcy_tech.get_json")
    def test_fetches_and_normalizes_mmcy_tech(self, mock_get_json):
        def side_effect(url, params=None, **kwargs):
            if "job-detail" in url:
                return self.SAMPLE_DETAIL_RESPONSE
            return self.SAMPLE_LIST_RESPONSE

        mock_get_json.side_effect = side_effect

        adapter = MMCYTechAdapter()
        result = adapter.run()

        assert result.success is True
        assert len(result.jobs) == 1  # Only Open job, Closed role filtered
        job = result.jobs[0]

        assert job.source == "mmcy_tech"
        assert job.company == "MMCY Tech"
        assert job.title == "Senior Full Stack Developer"
        assert "Addis Ababa" in job.location
        assert job.url == "https://careers.mmcytech.com/jobs/6afaa47ae558ec1c3"
        assert job.apply_url == "https://careers.mmcytech.com/jobs/6afaa47ae558ec1c3"
        assert job.source_job_url == "https://careers.mmcytech.com/jobs/6afaa47ae558ec1c3"
        assert job.eligibility == EligibilityType.ETHIOPIA
        assert job.ethiopia_eligible is True
        assert job.posted_at is not None

    @patch("backend.adapters.mmcy_tech.get_json")
    def test_mmcy_handles_network_error_gracefully(self, mock_get_json):
        mock_get_json.side_effect = RuntimeError("Connection timed out")
        adapter = MMCYTechAdapter()
        result = adapter.run()

        assert result.success is False
        assert "timed out" in result.error
        assert len(result.jobs) == 0


class TestJoobleAdapter:
    SAMPLE_JOOBLE_RESPONSE = {
        "totalCount": 1,
        "jobs": [
            {
                "id": "jb_9988",
                "title": "React Frontend Engineer",
                "company": "CloudWave Global",
                "location": "Remote",
                "snippet": "We are seeking a React developer. 100% remote worldwide.",
                "salary": "$80k - $100k",
                "source": "employer_direct",
                "type": "Full-time",
                "link": "https://example.com/apply/jb_9988",
                "updated": "2026-11-20T09:00:00.0000000",
            }
        ],
    }

    def test_jooble_skips_gracefully_when_no_api_key(self):
        adapter = JoobleAdapter(config={"jooble_api_key": ""})
        result = adapter.run()

        assert result.success is True
        assert len(result.jobs) == 0

    @patch("backend.adapters.jooble.post_json")
    def test_jooble_fetches_and_normalizes_with_api_key(self, mock_post_json):
        mock_post_json.return_value = self.SAMPLE_JOOBLE_RESPONSE
        adapter = JoobleAdapter(config={"jooble_api_key": "test_valid_key_123"})
        result = adapter.run()

        assert result.success is True
        assert len(result.jobs) >= 1
        job = result.jobs[0]

        assert job.source == "jooble"
        assert job.title == "React Frontend Engineer"
        assert job.company == "CloudWave Global"
        assert job.url == "https://example.com/apply/jb_9988"
        assert job.apply_url == "https://example.com/apply/jb_9988"
        assert job.source_job_url == "https://example.com/apply/jb_9988"
        assert job.posted_at is not None
        assert job.eligibility == EligibilityType.WORLDWIDE
        assert job.ethiopia_eligible is True


class TestLinkedInAdapter:
    def test_linkedin_reports_status_without_unauthorized_scraping(self):
        adapter = LinkedInAdapter()
        result = adapter.run()

        # Should not crash, and should not fabricate fake jobs
        assert result.success is True
        assert len(result.jobs) == 0
