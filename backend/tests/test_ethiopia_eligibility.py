"""
Tests for Ethiopia Candidate Eligibility and Filtering.
Verifies that:
- Fully remote worldwide jobs are classified as Worldwide and Ethiopia-eligible.
- Remote Africa jobs are classified as Africa and Ethiopia-eligible.
- Ethiopia-based jobs are classified as Ethiopia and Ethiopia-eligible.
- Relocation opportunities with confirmed visa sponsorship are distinguished and eligible.
- Country-restricted jobs (US, Canada, UK, EU only, etc.) are excluded from eligible results.
- Unknown eligibility is kept separate from worldwide and excluded from default notifications.
"""
from datetime import datetime, timedelta, timezone
import pytest

from backend.core.matcher import JobMatcher, MatchConfig, evaluate_ethiopia_eligibility
from backend.core.models import (
    BenefitStatus,
    EligibilityType,
    JobListing,
    RemoteType,
    SponsorshipStatus,
)


def make_test_job(
    title: str = "Frontend Developer",
    company: str = "TestCorp",
    location: str = "Remote",
    description: str = "",
    remote_type: RemoteType = RemoteType.UNKNOWN,
    remote_countries: list[str] = None,
    visa_sponsorship: BenefitStatus = BenefitStatus.NOT_CONFIRMED,
    relocation_support: BenefitStatus = BenefitStatus.NOT_CONFIRMED,
    hours_ago: float = 2.0,
) -> JobListing:
    now = datetime.now(timezone.utc)
    return JobListing(
        source="test",
        source_id="test_001",
        url="https://example.com/jobs/1",
        title=title,
        company=company,
        location=location,
        description=description,
        remote_type=remote_type,
        remote_countries=remote_countries or [],
        visa_sponsorship=visa_sponsorship,
        relocation_support=relocation_support,
        posted_at=now - timedelta(hours=hours_ago),
        timestamp_reliable=True,
    )


class TestEthiopiaCandidateEligibility:
    def test_worldwide_remote_job_is_eligible(self):
        job = make_test_job(
            title="Senior Product Designer",
            location="Worldwide",
            description="Work from anywhere in the world. 100% remote team.",
            remote_type=RemoteType.WORLDWIDE,
        )
        matcher = JobMatcher()
        matcher.match(job)

        assert job.eligibility == EligibilityType.WORLDWIDE
        assert job.ethiopia_eligible is True
        assert "worldwide" in job.eligibility_reason.lower()
        assert any("Eligible from Ethiopia" in r for r in job.match_reasons)

    def test_africa_remote_job_is_eligible(self):
        job = make_test_job(
            title="UI UX Designer",
            location="Remote - Africa",
            description="We are hiring across Africa. Sub-Saharan Africa timezone preferred.",
            remote_type=RemoteType.RESTRICTED,
        )
        matcher = JobMatcher()
        matcher.match(job)

        assert job.eligibility == EligibilityType.AFRICA
        assert job.ethiopia_eligible is True
        assert "africa" in job.eligibility_reason.lower()

    def test_ethiopia_based_job_is_eligible(self):
        job = make_test_job(
            title="Full Stack Engineer",
            company="MMCY Tech",
            location="Addis Ababa, Ethiopia",
            description="Work on exciting AI products from our Addis Ababa office.",
        )
        matcher = JobMatcher()
        matcher.match(job)

        assert job.eligibility == EligibilityType.ETHIOPIA
        assert job.ethiopia_eligible is True
        assert "ethiopia" in job.eligibility_reason.lower()

    def test_relocation_and_visa_sponsorship_is_distinguished_and_eligible(self):
        job = make_test_job(
            title="Senior React Developer",
            location="Berlin, Germany",
            description="Relocation assistance package provided. Visa sponsorship confirmed for international candidates.",
            visa_sponsorship=BenefitStatus.CONFIRMED,
            relocation_support=BenefitStatus.CONFIRMED,
        )
        matcher = JobMatcher()
        matcher.match(job)

        assert job.eligibility == EligibilityType.RELOCATION
        assert job.ethiopia_eligible is True
        # Must be distinct from fully remote worldwide
        assert job.eligibility != EligibilityType.WORLDWIDE

    def test_visa_sponsorship_without_relocation_does_not_make_onsite_eligible(self):
        # A visa mention without relocation support does not make an onsite foreign job eligible
        job = make_test_job(
            title="Frontend Developer",
            location="London, UK",
            description="On-site role in London. Possible visa sponsorship for exceptional talent.",
            remote_type=RemoteType.ONSITE,
            visa_sponsorship=BenefitStatus.CONFIRMED,
            relocation_support=BenefitStatus.NOT_CONFIRMED,
        )
        matcher = JobMatcher()
        matcher.match(job)

        assert job.eligibility != EligibilityType.RELOCATION
        assert job.ethiopia_eligible is False

    def test_country_restricted_job_excluding_ethiopia_is_filtered_out(self):
        # Remote but restricted to US only
        job_us = make_test_job(
            title="Frontend Engineer",
            location="Remote",
            description="Remote position — US only. Must be authorized to work in the US.",
            remote_type=RemoteType.RESTRICTED,
            remote_countries=["United States"],
        )
        matcher = JobMatcher()
        matcher.match(job_us)

        assert job_us.eligibility == EligibilityType.RESTRICTED
        assert job_us.ethiopia_eligible is False
        assert any("Ineligible from Ethiopia" in r for r in job_us.match_reasons)

        # UK only
        job_uk = make_test_job(
            title="WordPress Developer",
            location="United Kingdom",
            description="Must reside in the UK. UK only.",
        )
        matcher.match(job_uk)
        assert job_uk.eligibility == EligibilityType.RESTRICTED
        assert job_uk.ethiopia_eligible is False

    def test_unknown_eligibility_is_not_classified_as_worldwide_and_ineligible(self):
        # Unclear location without explicit remote scope or country list
        job_unknown = make_test_job(
            title="UI Designer",
            location="Remote",
            description="Looking for a talented UI designer with Figma skills.",
            remote_type=RemoteType.UNKNOWN,
        )
        matcher = JobMatcher()
        matcher.match(job_unknown)

        assert job_unknown.eligibility == EligibilityType.UNKNOWN
        assert job_unknown.ethiopia_eligible is False
        assert job_unknown.eligibility != EligibilityType.WORLDWIDE

    def test_remote_restricted_with_unclear_scope_is_not_worldwide(self):
        job = make_test_job(
            title="Web Developer",
            location="Remote (Restricted)",
            description="Remote position for candidate in specific time zones.",
            remote_type=RemoteType.RESTRICTED,
        )
        matcher = JobMatcher()
        matcher.match(job)

        assert job.eligibility == EligibilityType.RESTRICTED
        assert job.ethiopia_eligible is False
        assert job.eligibility != EligibilityType.WORLDWIDE

    def test_missing_location_and_no_remote_evidence_stays_unknown(self):
        job = make_test_job(
            title="UI/UX Designer",
            location="",
            description="Figma, prototyping, and design systems.",
            remote_type=RemoteType.UNKNOWN,
        )
        matcher = JobMatcher()
        matcher.match(job)

        assert job.eligibility == EligibilityType.UNKNOWN
        assert job.ethiopia_eligible is False
        assert job.eligibility != EligibilityType.WORLDWIDE
        assert job.eligibility != EligibilityType.RESTRICTED
