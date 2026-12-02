"""
Rule-based job matching engine.
Transparent, configurable, no paid AI required.
"""
from __future__ import annotations

import re
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from backend.core.models import (
    BenefitStatus,
    EligibilityType,
    JobListing,
    MatchCategory,
    RemoteType,
    SponsorshipStatus,
)
from backend.core.time_utils import to_utc

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Keyword definitions
# ---------------------------------------------------------------------------

DESIGN_TITLE_KEYWORDS = [
    "ui/ux", "ui ux", "ux/ui", "ux designer", "ui designer",
    "product designer", "web designer", "interaction designer",
    "visual designer", "graphic designer", "brand designer",
    "brand and visual designer", "brand & visual designer",
    "figma designer", "ux researcher",
    "user experience", "user interface", "design lead",
    "senior designer", "junior designer", "design engineer",
    "motion designer",  # borderline but keep
]

FRONTEND_TITLE_KEYWORDS = [
    "frontend", "front-end", "front end",
    "react developer", "react engineer",
    "javascript developer", "javascript engineer",
    "typescript developer", "typescript engineer",
    "next.js", "nextjs",
    "vue developer", "vue engineer",
    "angular developer", "angular engineer",
    "ui developer", "ui engineer",
    "web developer", "web engineer",
    "software engineer",  # only when combined with FE skills
]

WORDPRESS_TITLE_KEYWORDS = [
    "wordpress", "wp developer", "wp engineer",
    "elementor", "divi",
]

MARKETING_TITLE_KEYWORDS = [
    "digital marketing specialist", "digital marketing",
    "seo specialist", "social media manager",
    "digital content creator", "content creator",
]

SKILL_KEYWORDS = {
    "figma": 15,
    "sketch": 10,
    "adobe xd": 10,
    "photoshop": 8,
    "illustrator": 8,
    "branding": 8,
    "prototyping": 8,
    "wireframe": 8,
    "design system": 12,
    "component library": 8,
    "responsive design": 8,
    "accessibility": 8,
    "wcag": 10,
    "aria": 6,
    "react": 12,
    "typescript": 10,
    "javascript": 8,
    "next.js": 10,
    "nextjs": 10,
    "html": 6,
    "css": 6,
    "tailwind": 8,
    "sass": 5,
    "storybook": 8,
    "user research": 10,
    "usability testing": 10,
    "a/b testing": 6,
    "information architecture": 8,
    "interaction design": 10,
    "wordpress": 8,
    "elementor": 5,
    "vue": 6,
    "svelte": 6,
    "graphql": 5,
    "rest api": 4,
    "seo": 10,
    "google analytics": 8,
    "social media": 8,
    "meta ads": 8,
    "google ads": 8,
    "content creation": 8,
}

EXCLUSION_KEYWORDS = [
    "data scientist", "machine learning", "deep learning",
    "devops", "sre", "infrastructure", "backend only",
    "sales", "account executive", "account manager",
    "copywriter", "content writer",
    "game designer",  # unless combined with UX
    "print designer",
    "hr manager", "recruiter",
    "financial analyst", "accountant",
    "physician", "nurse", "doctor",
    "mechanical engineer", "electrical engineer",
]

SPONSORSHIP_POSITIVE = [
    "visa sponsorship", "employment visa provided", "residence visa provided",
    "uae visa provided", "company provides visa", "work permit sponsorship",
    "sponsor visa", "will sponsor", "sponsorship available", "visa support",
    "work permit", "we sponsor",
]

SPONSORSHIP_NEGATIVE = [
    "no sponsorship", "no visa sponsorship", "no visa provided", "no visa",
    "will not sponsor", "not sponsor", "must be authorized",
    "must be eligible to work", "must have valid uae visa", "own visa",
    "citizen only", "permanent resident only",
    "us citizen", "uk citizen", "eu citizen",
    "right to work",
]

RELOCATION_NEGATIVE = [
    "no relocation", "relocation not provided", "relocation not offered",
    "without relocation",
]

FLIGHT_POSITIVE = [
    "flight ticket provided", "flight tickets provided", "flight ticket covered",
    "flight tickets covered", "flight covered", "flights covered",
    "company-paid flight", "company paid flight", "company-provided flight",
    "company provided flight", "paid flight", "annual flight", "return flight",
    "air ticket provided", "air ticket covered", "airfare provided",
    "airfare covered", "airfare included", "flight allowance",
    "joining ticket", "repatriation ticket",
]

FLIGHT_NEGATIVE = [
    "no flight", "no flights", "no airfare", "flights not covered",
    "flight not covered", "flight ticket not covered", "flight tickets not covered",
    "flight ticket not provided", "airfare not included", "airfare not covered",
    "flight not provided", "without flight",
]

ACCOMMODATION_POSITIVE = [
    "accommodation provided", "accommodation covered", "accommodation included",
    "company-provided accommodation", "company provided accommodation",
    "company-paid accommodation", "company paid accommodation",
    "company accommodation", "free accommodation", "staff accommodation",
    "furnished accommodation", "temporary accommodation", "hotel stay provided",
    "housing provided", "housing covered", "housing included",
    "housing allowance", "company housing",
]

ACCOMMODATION_NEGATIVE = [
    "no accommodation", "no housing", "housing not provided",
    "housing not covered", "housing not included", "accommodation not included",
    "accommodation not provided", "accommodation not covered",
    "accommodation not available", "without accommodation", "without housing",
]

_AMBIGUITY_QUALIFIER_RE = re.compile(
    r"\b(?:may|might|could|possible|possibly|subject to|depending on|"
    r"case-by-case|case by case|discretionary|if applicable|if needed|"
    r"if required|not guaranteed|negotiable|upon request|tbd)\b"
)
_LEADING_CONDITIONAL_RE = re.compile(
    r"^(?:subject to|depending on|if |upon |on a case|at discretion|unless |provided that)"
)
_SUBCLAUSE_SPLIT_RE = re.compile(r"(?:,+|\band\b|\bbut\b)")
_SENTENCE_SPLIT_RE = re.compile(r"[.;!\n•]+")
_LOCAL_NEGATION_RE = re.compile(r"\b(?:no|not|without|never|neither)\b")

_VISA_POS_PATTERNS = [re.compile(rf"\b{re.escape(p)}") for p in SPONSORSHIP_POSITIVE]
_VISA_NEG_PATTERNS = [
    re.compile(rf"\b{re.escape(p)}") for p in SPONSORSHIP_NEGATIVE
] + [
    re.compile(r"\b(?:no|neither)\s+[\w\s,/-]{0,25}\b(?:or|nor)\s+(?:visa\s+)?sponsorship\b"),
    re.compile(r"\bvisa(?:\s+sponsorship)?\b[^.;!\n]{0,25}\bnot\s+(?:provided|covered|available|offered|sponsored)\b"),
]

_RELOC_POS_PATTERNS = [
    re.compile(rf"\b{re.escape(p)}\b")
    for p in ("relocation package", "relocation assistance", "relocation support", "relocation provided", "relocation covered", "relocation", "relocate")
]
_RELOC_NEG_PATTERNS = [
    re.compile(rf"\b{re.escape(p)}") for p in RELOCATION_NEGATIVE
] + [
    re.compile(r"\b(?:no|neither)\s+[\w\s,/-]{0,25}\b(?:or|nor)\s+relocation\b"),
    re.compile(r"\brelocation\b[^.;!\n]{0,25}\bnot\s+(?:provided|covered|available|offered|supported)\b"),
]

_FLIGHT_POS_PATTERNS = [
    re.compile(r"\b(?:flight|air)\s*tickets?\s+(?:are\s+|is\s+|will\s+be\s+)?(?:provided|covered|included|offered|reimbursed)\b"),
    re.compile(r"\bflights?\s+(?:are\s+|is\s+|will\s+be\s+)?(?:covered|provided|included|offered)\b"),
    re.compile(r"\b(?:company|employer)[-\s]+(?:paid|provided)\s+(?:return\s+|annual\s+)?flights?(?:\s+tickets?)?\b"),
    re.compile(r"\b(?:paid\s+flight|(?:annual|return|joining|repatriation)\s+(?:flight|ticket))(?:\s+(?:tickets?|provided|covered|included|allowance))?\b"),
    re.compile(r"\bairfare\s+(?:is\s+|will\s+be\s+)?(?:provided|covered|included|reimbursed)\b"),
    re.compile(r"\bflight\s+allowance\b"),
]
_FLIGHT_NEG_PATTERNS = [
    re.compile(rf"\b{re.escape(p)}\b") for p in FLIGHT_NEGATIVE
] + [
    re.compile(r"\b(?:flight|flights|air\s*ticket|airfare)s?\b[^.;!\n]{0,30}\bnot\s+(?:covered|provided|included|offered|reimbursed)\b"),
    re.compile(r"\b(?:no|neither|without)\s+[\w\s,/-]{0,25}\b(?:or|nor)\s+(?:return\s+|annual\s+|air\s+)?(?:flight|flights|airfare|flight tickets?)\b"),
]

_ACCOMMODATION_POS_PATTERNS = [
    re.compile(r"\b(?:company|employer)[-\s]+(?:paid|provided)\s+(?:furnished\s+|temporary\s+)?(?:accommodation|housing)\b"),
    re.compile(r"\b(?:furnished|temporary|staff|free|company)\s+(?:accommodation|housing)\b"),
    re.compile(r"\b(?:accommodation|housing)\s+(?:is\s+|are\s+|will\s+be\s+)?(?:provided|covered|included|offered|arranged)\b"),
    re.compile(r"\bhousing\s+allowance\b"),
    re.compile(r"\bhotel\s+stay\s+provided\b"),
]
_ACCOMMODATION_NEG_PATTERNS = [
    re.compile(rf"\b{re.escape(p)}\b") for p in ACCOMMODATION_NEGATIVE
] + [
    re.compile(r"\b(?:accommodation|housing)\b[^.;!\n]{0,30}\bnot\s+(?:covered|provided|included|offered|available|arranged)\b"),
    re.compile(r"\b(?:no|neither|without)\s+[\w\s,/-]{0,25}\b(?:or|nor)\s+(?:company[- ]+|furnished\s+|staff\s+)?(?:accommodation|housing)\b"),
]

UAE_EMIRATES = [
    ("dubai", "Dubai, UAE"),
    ("abu dhabi", "Abu Dhabi, UAE"),
    ("sharjah", "Sharjah, UAE"),
    ("ajman", "Ajman, UAE"),
    ("ras al khaimah", "Ras Al Khaimah, UAE"),
    ("fujairah", "Fujairah, UAE"),
    ("umm al quwain", "Umm Al Quwain, UAE"),
]

REMOTE_WORLDWIDE_SIGNALS = [
    "remote worldwide", "work from anywhere", "fully remote",
    "anywhere in the world", "global remote", "remote global",
    "open to all countries", "all timezones",
    "100% remote",
]

REMOTE_RESTRICTED_SIGNALS = [
    "us only", "usa only", "uk only", "eu only",
    "europe only", "must be in", "based in",
    "north america only", "canada only",
    "australia only", "latam only",
]

_NON_REMOTE_RE = re.compile(r"\b(?:no|not|non)[-\s]+remote\b")

RELOCATION_SIGNALS = [
    "relocation", "relocate", "relocation package",
    "relocation assistance", "relocation support",
]


def detect_remote_type(text: str, location: str = "") -> RemoteType:
    """
    Detect remote eligibility from job text and location strings.
    Requires explicit remote eligibility signals rather than inferring restrictions
    from location names alone (e.g., UAE cities without remote indicators stay UNKNOWN).
    """
    combined = f"{text or ''} {location or ''}".lower()
    is_explicit_non_remote = bool(_NON_REMOTE_RE.search(combined))

    if not is_explicit_non_remote:
        for signal in REMOTE_WORLDWIDE_SIGNALS:
            if signal in combined:
                return RemoteType.WORLDWIDE
        for signal in REMOTE_RESTRICTED_SIGNALS:
            if signal in combined:
                return RemoteType.RESTRICTED
        if "remote" in combined:
            return RemoteType.RESTRICTED  # Remote but unclear scope → restricted

    if any(x in combined for x in ("hybrid", "flexible")):
        return RemoteType.HYBRID
    if any(x in combined for x in ("onsite", "on-site", "in office", "in-office")):
        return RemoteType.ONSITE
    return RemoteType.UNKNOWN


def _merge_remote_type(adapter_remote: RemoteType, detected_remote: RemoteType) -> RemoteType:
    """
    Merge adapter-level structured remote metadata with text/location detection.
    Preserves structured adapter classifications when text lacks remote keywords, while
    allowing text restrictions/hybrid/on-site signals to refine unspecific WORLDWIDE defaults.
    """
    if adapter_remote == RemoteType.UNKNOWN:
        return detected_remote
    if detected_remote == RemoteType.UNKNOWN:
        return adapter_remote
    if adapter_remote == RemoteType.WORLDWIDE and detected_remote in (
        RemoteType.RESTRICTED,
        RemoteType.HYBRID,
        RemoteType.ONSITE,
    ):
        return detected_remote
    return adapter_remote


def evaluate_ethiopia_eligibility(
    job: JobListing,
    combined_text: str = "",
    adapter_remote: Optional[RemoteType] = None,
) -> tuple[EligibilityType, bool, str]:
    """
    Evaluate job availability for an applicant residing in Ethiopia.
    Returns:
        (EligibilityType, ethiopia_eligible, reason)

    Categories:
    - ETHIOPIA: Explicitly accepts Ethiopia or based in Ethiopia (e.g. Addis Ababa, MMCY Tech).
    - AFRICA: Remote role open to applicants across Africa / Sub-Saharan Africa.
    - WORLDWIDE: Fully remote worldwide / work from anywhere.
    - RELOCATION: Viable advertised relocation and confirmed visa sponsorship route.
    - RESTRICTED: Restricted to US, Canada, UK, EU, or specific countries excluding Ethiopia.
    - UNKNOWN: Eligibility unverified or location restrictions unclear.
    """
    text = (combined_text or f"{job.title} {job.description} {job.location} {job.work_location}").lower()
    loc = (job.location or "").lower()
    work_loc = (job.work_location or "").lower()
    countries = [c.lower().strip() for c in (job.remote_countries or []) if c.strip()]

    # 1. Explicit Ethiopia
    if (
        "ethiopia" in countries
        or "ethiopia" in loc
        or "addis ababa" in loc
        or "ethiopia" in work_loc
        or "addis ababa" in work_loc
        or "ethiopia" in text
        or "addis ababa" in text
    ):
        return EligibilityType.ETHIOPIA, True, "Based in or explicitly open to applicants in Ethiopia"

    # 2. Explicit Africa
    if (
        "africa" in countries
        or "sub-saharan africa" in countries
        or any(
            s in text
            for s in (
                "remote - africa",
                "remote africa",
                "open to africa",
                "africa only",
                "africa timezone",
                "based in africa",
                "sub-saharan africa",
                "east africa",
            )
        )
    ):
        return EligibilityType.AFRICA, True, "Remote role explicitly open to applicants in Africa"

    # 3. Relocation & Visa Sponsorship (viable route for Ethiopian applicant)
    has_confirmed_visa = (
        job.visa_sponsorship == BenefitStatus.CONFIRMED
        or job.sponsorship == SponsorshipStatus.SPONSORED
    )
    has_relocation = (
        job.relocation_support == BenefitStatus.CONFIRMED
        or job.flight_covered == BenefitStatus.CONFIRMED
        or job.accommodation_covered == BenefitStatus.CONFIRMED
        or job.relocation_offered
    )
    if has_confirmed_visa and has_relocation:
        if not any(x in text for x in ("no international", "must already reside", "no visa")):
            return EligibilityType.RELOCATION, True, "Viable visa sponsorship and relocation support confirmed"

    # 4. Check for explicit Country/Region restrictions excluding Ethiopia
    restricted_keywords = (
        "us only", "usa only", "uk only", "eu only", "europe only", "north america only",
        "canada only", "latam only", "australia only", "germany only", "netherlands only",
        "must reside in", "must be located in", "must be based in",
        "authorized to work in the us", "us citizenship", "right to work in the uk",
        "us work authorization", "eligible to work in the us", "eligible to work in the uk",
    )
    if any(k in text for k in restricted_keywords):
        return EligibilityType.RESTRICTED, False, "Restricted to specific countries/regions excluding Ethiopia"

    if countries and not any(c in ("worldwide", "anywhere", "global", "all") for c in countries):
        return EligibilityType.RESTRICTED, False, f"Restricted to: {', '.join(job.remote_countries[:3])}"

    # 5. On-site or hybrid in another country without relocation/sponsorship
    if job.remote_type in (RemoteType.ONSITE, RemoteType.HYBRID):
        return EligibilityType.RESTRICTED, False, f"Onsite/hybrid role in {job.location or 'another country'} without relocation support"

    # 6. Genuinely unrestricted worldwide remote
    if job.remote_type == RemoteType.WORLDWIDE or any(s in text for s in REMOTE_WORLDWIDE_SIGNALS):
        return EligibilityType.WORLDWIDE, True, "Fully remote worldwide — open to applicants from Ethiopia"

    # 7. Fallback: Restricted only when there is evidence of a restriction, else Unknown
    has_restriction_evidence = (
        adapter_remote == RemoteType.RESTRICTED
        or any(s in text for s in REMOTE_RESTRICTED_SIGNALS)
        or any(
            k in text
            for k in (
                "restricted",
                "specific time zone",
                "specific timezone",
                "time zone",
                "timezone",
                "eligible countries",
                "selected countries",
            )
        )
    )
    if job.remote_type == RemoteType.RESTRICTED and has_restriction_evidence:
        return EligibilityType.RESTRICTED, False, "Remote role with restricted geographic scope"

    return EligibilityType.UNKNOWN, False, "Eligibility unverified for applicants residing in Ethiopia"


@dataclass
class MatchConfig:
    min_title_score: int = 30
    skill_weight_multiplier: float = 1.0
    include_wordpress: bool = True
    include_related: bool = True
    max_posting_age_hours: float = 24.0
    enforce_age_filter: bool = True
    # Titles that immediately score very high
    high_value_titles: list[str] = field(default_factory=lambda: [
        "ux designer", "ui designer", "ui/ux", "product designer",
        "interaction designer", "design engineer", "web designer",
    ])


class JobMatcher:
    """
    Transparent rule-based matcher.
    Enforces the strict 24-hour UTC posting age rule centrally across all sources,
    and returns a score 0–100 with human-readable reasons.
    """

    def __init__(self, config: Optional[MatchConfig] = None):
        self.config = config or MatchConfig()

    def evaluate_posting_age(
        self, job: JobListing, now: Optional[datetime] = None
    ) -> tuple[bool, str]:
        """
        Verify that the job's original publication timestamp is reliable and within
        [0, max_posting_age_hours] in UTC.

        Updates job.age_hours, job.age_filter_passed, and job.exclusion_reason.
        """
        now_utc = to_utc(now) if now is not None else datetime.now(timezone.utc)
        if now_utc is None:
            now_utc = now.replace(tzinfo=timezone.utc)  # type: ignore[union-attr]

        effective_dt = job.posted_at
        using_verified_repost = False
        if effective_dt is None:
            if job.updated_at is not None and job.is_repost:
                effective_dt = job.updated_at
                using_verified_repost = True
            elif job.updated_at is not None:
                reason = (
                    "Excluded by age filter: source only provided last-updated timestamp, "
                    "not original posting date"
                )
                job.age_filter_passed = False
                job.exclusion_reason = reason
                return False, reason
            else:
                reason = "Excluded by age filter: missing or unreliable original posting date"
                job.age_filter_passed = False
                job.exclusion_reason = reason
                return False, reason

        if not using_verified_repost and not job.timestamp_reliable:
            reason = "Excluded by age filter: source posting timestamp is ambiguous or unreliable"
            job.age_filter_passed = False
            job.exclusion_reason = reason
            return False, reason

        posted_utc = to_utc(effective_dt)
        if posted_utc is None:
            reason = (
                "Excluded by age filter: original posting timestamp lacks timezone "
                "(cannot verify UTC age)"
            )
            job.age_filter_passed = False
            job.exclusion_reason = reason
            return False, reason

        age_seconds = (now_utc - posted_utc).total_seconds()
        age_hours = age_seconds / 3600.0
        job.age_hours = round(age_hours, 2)

        if age_seconds < 0:
            reason = (
                f"Excluded by age filter: posting timestamp is in the future "
                f"({age_hours:.2f}h, unreliable)"
            )
            job.age_filter_passed = False
            job.exclusion_reason = reason
            return False, reason

        max_hours = self.config.max_posting_age_hours
        if age_hours > max_hours:
            reason = (
                f"Excluded by age filter: posted {age_hours:.1f}h ago "
                f"(exceeds {max_hours:g}h limit)"
            )
            job.age_filter_passed = False
            job.exclusion_reason = reason
            return False, reason

        job.age_filter_passed = True
        job.exclusion_reason = ""
        return True, f"Posted {age_hours:.1f}h ago (within {max_hours:g}h UTC window)"

    def match(self, job: JobListing, now: Optional[datetime] = None) -> JobListing:
        """
        Score and categorize a job, enforcing the strict posting-age filter centrally.
        Mutates job in place and returns it.
        """
        if self.config.enforce_age_filter:
            age_ok, age_reason = self.evaluate_posting_age(job, now=now)
            if not age_ok:
                job.match_score = 0
                job.match_reasons = [age_reason]
                job.match_category = MatchCategory.IRRELEVANT
                return job

        title_lower = job.title.lower()
        desc_lower = (job.description or "").lower()
        combined = f"{title_lower} {desc_lower}"

        reasons: list[str] = []
        score = 0
        category = MatchCategory.IRRELEVANT

        # --- Exclusions first ---
        for excl in EXCLUSION_KEYWORDS:
            if excl in title_lower:
                # Exception: "game designer" in title but also "ux" → not excluded
                if excl == "game designer" and "ux" in combined:
                    continue
                reason = f"Excluded: title contains '{excl}'"
                job.match_score = 0
                job.exclusion_reason = reason
                job.match_reasons = [reason]
                job.match_category = MatchCategory.IRRELEVANT
                return job

        # --- Title scoring ---
        title_score, title_reasons, detected_category = self._score_title(title_lower)
        score += title_score
        reasons.extend(title_reasons)
        if detected_category != MatchCategory.IRRELEVANT:
            category = detected_category

        # --- Skill scoring (from description) ---
        skill_score, skill_reasons = self._score_skills(combined)
        score += min(skill_score, 35)  # cap skill bonus
        reasons.extend(skill_reasons)

        # --- Determine remote type, benefits & UAE location ---
        adapter_remote = job.remote_type
        detected_remote = self._detect_remote(combined, job.location)
        job.remote_type = _merge_remote_type(adapter_remote, detected_remote)
        job.work_location = self._detect_work_location(job.location, combined) or job.location

        job.visa_sponsorship = self._detect_visa_benefit(combined)
        if job.visa_sponsorship == BenefitStatus.CONFIRMED:
            job.sponsorship = SponsorshipStatus.SPONSORED
        elif job.visa_sponsorship == BenefitStatus.UNAVAILABLE:
            job.sponsorship = SponsorshipStatus.NOT_SPONSORED
        else:
            job.sponsorship = SponsorshipStatus.UNKNOWN

        job.relocation_support = self._detect_relocation_benefit(combined)
        job.relocation_offered = job.relocation_support == BenefitStatus.CONFIRMED
        job.flight_covered = self._detect_benefit(
            combined, _FLIGHT_POS_PATTERNS, _FLIGHT_NEG_PATTERNS
        )
        job.accommodation_covered = self._detect_benefit(
            combined, _ACCOMMODATION_POS_PATTERNS, _ACCOMMODATION_NEG_PATTERNS
        )

        # --- Seniority extraction ---
        job.seniority = self._extract_seniority(title_lower + " " + desc_lower[:500])

        # --- Eligibility & benefit priority bonuses ---
        combined_with_loc = f"{combined} {(job.location or '').lower()}"

        # Evaluate Ethiopia Candidate Eligibility
        eligibility, ethiopia_eligible, eligibility_reason = evaluate_ethiopia_eligibility(
            job, combined_text=combined_with_loc, adapter_remote=adapter_remote
        )
        job.eligibility = eligibility
        job.ethiopia_eligible = ethiopia_eligible
        job.eligibility_reason = eligibility_reason

        if job.eligibility == EligibilityType.ETHIOPIA:
            score += 15
            reasons.append("Eligible from Ethiopia: Based in / open to Ethiopia (+15)")
        elif job.eligibility == EligibilityType.AFRICA:
            score += 12
            reasons.append("Eligible from Ethiopia: Remote Africa (+12)")
        elif job.eligibility == EligibilityType.WORLDWIDE:
            score += 10
            reasons.append("Eligible from Ethiopia: Remote worldwide (+10)")
        elif job.eligibility == EligibilityType.RELOCATION:
            score += 8
            reasons.append("Eligible from Ethiopia: Relocation & visa sponsorship (+8)")
        elif job.eligibility == EligibilityType.RESTRICTED:
            score = max(0, score - 15)
            reasons.append("Ineligible from Ethiopia: Country restricted (-15)")
        elif job.eligibility == EligibilityType.UNKNOWN:
            reasons.append("Eligibility unverified for Ethiopia")

        if job.visa_sponsorship == BenefitStatus.CONFIRMED:
            score += 15
            reasons.append("Visa sponsorship confirmed")
        if job.relocation_support == BenefitStatus.CONFIRMED:
            score += 8
            reasons.append("Relocation support confirmed")
        if job.flight_covered == BenefitStatus.CONFIRMED:
            score += 5
            reasons.append("Flight ticket covered")
        if job.accommodation_covered == BenefitStatus.CONFIRMED:
            score += 5
            reasons.append("Accommodation covered")

        # --- Clamp ---
        score = max(0, min(100, score))
        job.match_score = score
        job.match_reasons = reasons[:8]  # keep top 8
        job.match_category = category if score >= self.config.min_title_score else MatchCategory.IRRELEVANT
        return job

    def _score_title(self, title: str) -> tuple[int, list[str], MatchCategory]:
        reasons = []
        score = 0
        category = MatchCategory.IRRELEVANT

        # High-value design titles
        for kw in DESIGN_TITLE_KEYWORDS:
            if kw in title:
                score = 60
                reasons.append(f"Title matches design role: '{kw}'")
                category = MatchCategory.DESIGN
                break

        # WordPress
        if category == MatchCategory.IRRELEVANT:
            for kw in WORDPRESS_TITLE_KEYWORDS:
                if kw in title:
                    score = 55
                    reasons.append(f"Title matches WordPress role: '{kw}'")
                    category = MatchCategory.WORDPRESS
                    break

        # Frontend
        if category == MatchCategory.IRRELEVANT:
            for kw in FRONTEND_TITLE_KEYWORDS:
                if kw in title:
                    score = 55
                    reasons.append(f"Title matches frontend role: '{kw}'")
                    category = MatchCategory.FRONTEND
                    break

        # Digital Marketing / SEO / Social Media / Content Creator
        if category == MatchCategory.IRRELEVANT:
            for kw in MARKETING_TITLE_KEYWORDS:
                if kw in title:
                    score = 55
                    reasons.append(f"Title matches digital marketing role: '{kw}'")
                    category = MatchCategory.MARKETING
                    break

        return score, reasons, category

    def _score_skills(self, text: str) -> tuple[int, list[str]]:
        total = 0
        reasons = []
        for skill, weight in SKILL_KEYWORDS.items():
            if skill in text:
                adjusted = int(weight * self.config.skill_weight_multiplier)
                total += adjusted
                reasons.append(f"Skill: {skill} (+{adjusted})")
                if len(reasons) >= 5:  # limit verbose output
                    break
        return total, reasons

    def _detect_remote(self, text: str, location: str) -> RemoteType:
        return detect_remote_type(text, location)

    def _detect_sponsorship(self, text: str) -> SponsorshipStatus:
        status = self._detect_visa_benefit(text)
        if status == BenefitStatus.CONFIRMED:
            return SponsorshipStatus.SPONSORED
        if status == BenefitStatus.UNAVAILABLE:
            return SponsorshipStatus.NOT_SPONSORED
        return SponsorshipStatus.UNKNOWN

    def _detect_benefit(
        self,
        text: str,
        positive: list[str] | list[re.Pattern[str]],
        negative: list[str] | list[re.Pattern[str]],
    ) -> BenefitStatus:
        """
        Evaluate a single benefit status (`UNAVAILABLE`, `CONFIRMED`, or `NOT_CONFIRMED`).
        Checks explicit negatives first, then confirms positive clauses unless negated
        or qualified by ambiguity/possibility phrasing.
        """
        neg_patterns = [
            p if isinstance(p, re.Pattern) else re.compile(re.escape(p)) for p in negative
        ]
        for pat in neg_patterns:
            if pat.search(text):
                return BenefitStatus.UNAVAILABLE

        pos_patterns = [
            p if isinstance(p, re.Pattern) else re.compile(re.escape(p)) for p in positive
        ]
        for sentence in _SENTENCE_SPLIT_RE.split(text):
            clauses = [c.strip() for c in _SUBCLAUSE_SPLIT_RE.split(sentence) if c.strip()]
            for idx, clause in enumerate(clauses):
                for pat in pos_patterns:
                    if not pat.search(clause):
                        continue
                    if _LOCAL_NEGATION_RE.search(clause):
                        continue
                    if _AMBIGUITY_QUALIFIER_RE.search(clause):
                        continue
                    if idx + 1 < len(clauses) and _LEADING_CONDITIONAL_RE.match(clauses[idx + 1]):
                        continue
                    return BenefitStatus.CONFIRMED
        return BenefitStatus.NOT_CONFIRMED

    def _detect_visa_benefit(self, text: str) -> BenefitStatus:
        return self._detect_benefit(text, _VISA_POS_PATTERNS, _VISA_NEG_PATTERNS)

    def _detect_relocation_benefit(self, text: str) -> BenefitStatus:
        return self._detect_benefit(text, _RELOC_POS_PATTERNS, _RELOC_NEG_PATTERNS)

    def _detect_work_location(self, location: str, text: str) -> str:
        loc_lower = (location or "").lower()
        for token, canonical in UAE_EMIRATES:
            if token in loc_lower or token in text:
                return canonical
        if "united arab emirates" in loc_lower or re.search(r"\buae\b", loc_lower):
            return "UAE"
        return location or ""

    def _extract_seniority(self, text: str) -> str:
        if any(w in text for w in ["lead", "principal", "staff", "head of"]):
            return "lead"
        if any(w in text for w in ["senior", "sr.", "sr "]):
            return "senior"
        if any(w in text for w in ["mid-level", "mid level", "intermediate"]):
            return "mid"
        if any(w in text for w in ["junior", "jr.", "entry level", "entry-level", "graduate"]):
            return "junior"
        return ""
