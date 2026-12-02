"""
Main collector entry point.
Orchestrates all adapters → matcher → deduplicator → storage → notifier.
"""
from __future__ import annotations

import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

# Configure logging before any imports
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
    ],
)

logger = logging.getLogger("collector")


def run_collection() -> None:
    """Main collection loop. Run all adapters, match, deduplicate, store, notify."""
    from backend.core.config import get_config
    from backend.core.matcher import JobMatcher, MatchConfig
    from backend.core.storage import Storage
    from backend.core.deduplicator import Deduplicator
    from backend.core.http_client import clear_cache
    from backend.core.notifier import GmailNotifier, TelegramNotifier
    from backend.adapters.registry import get_enabled_adapters, load_sources_config
    from backend.adapters.uae_sources import build_uae_source_status

    clear_cache()
    config = get_config()

    # Validate config
    warnings = config.validate()
    for warn in warnings:
        logger.warning("Config notice: %s", warn)

    # Initialize components with repository-based state storage
    storage = Storage(state_path=config.state_file_path)
    deduplicator = Deduplicator(storage)
    matcher = JobMatcher(MatchConfig(max_posting_age_hours=config.max_posting_age_hours))

    sources_config = load_sources_config()
    disabled = sources_config.get("disabled_sources", [])
    adapters = get_enabled_adapters(disabled_sources=disabled, sources_config=sources_config)

    logger.info("Starting collection run with %d adapters", len(adapters))
    start_time = datetime.now(timezone.utc)

    all_new_jobs = []
    source_results = []

    for adapter in adapters:
        logger.info("--- Running adapter: %s ---", adapter.DISPLAY_NAME)
        result = adapter.run()
        source_results.append(result)

        # Log run to storage
        storage.log_source_run(
            source=result.source,
            success=result.success,
            jobs_found=len(result.jobs),
            error=result.error,
        )

        if not result.success or not result.jobs:
            if result.error:
                logger.warning("%s: %s", result.source, result.error)
            continue

        # Record verified check time and human-readable source name only on successful run
        checked_at_utc = datetime.now(timezone.utc)
        for job in result.jobs:
            if job.last_checked_at is None:
                job.last_checked_at = checked_at_utc
            if not job.source_name or job.source_name == job.source:
                job.source_name = adapter.DISPLAY_NAME
            if not job.source_job_url:
                job.source_job_url = job.url

        # Match jobs (enforces strict UTC posting age filter centrally)
        matched = []
        age_excluded = 0
        for job in result.jobs:
            matcher.match(job)
            if not job.age_filter_passed:
                age_excluded += 1
                logger.debug(
                    "%s: age-excluded '%s' (%s) | source_ts=%s | detected_at=%s | reason=%s",
                    result.source,
                    job.title,
                    job.company,
                    job.source_timestamp_raw or job.posted_at,
                    job.detected_at.isoformat(),
                    job.exclusion_reason,
                )
                storage.log_excluded_job(job.to_dict())
                continue
            if job.match_score >= config.min_match_score:
                matched.append(job)

        logger.info(
            "%s: %d total → %d matched (score >= %d, %d age-excluded)",
            result.source, len(result.jobs), len(matched), config.min_match_score, age_excluded
        )

        # Deduplicate
        new_jobs = deduplicator.filter_new(matched)
        logger.info("%s: %d are genuinely new", result.source, len(new_jobs))

        # Store
        if new_jobs:
            count = storage.upsert_jobs([j.to_dict() for j in new_jobs])
            for job in new_jobs:
                deduplicator.mark_seen(job)
            all_new_jobs.extend(new_jobs)
            logger.info("%s: stored %d new jobs", result.source, count)

    logger.info(
        "Collection complete: %d total new matching jobs across all sources",
        len(all_new_jobs)
    )

    # Recheck age filter immediately before sending notifications
    pre_notify_now = datetime.now(timezone.utc)
    notify_jobs = []
    expired_before_notify = []
    for job in all_new_jobs:
        if job.match_score < config.notification_min_score:
            continue
        # Strict Ethiopia eligibility: only notify for jobs verified open to applicants from Ethiopia
        if not job.ethiopia_eligible:
            logger.info(
                "Notification skipped for non-Ethiopia eligible job '%s' (%s) | eligibility=%s | reason=%s",
                job.title,
                job.company,
                job.eligibility.value if hasattr(job.eligibility, "value") else job.eligibility,
                job.eligibility_reason,
            )
            continue
        passed, reason = matcher.evaluate_posting_age(job, now=pre_notify_now)
        if not passed:
            logger.info(
                "Pre-notification age recheck excluded '%s' (%s) | source_ts=%s | detected_at=%s | reason=%s",
                job.title,
                job.company,
                job.source_timestamp_raw or job.posted_at,
                job.detected_at.isoformat(),
                reason,
            )
            storage.log_excluded_job(job.to_dict())
            expired_before_notify.append(job)
            continue
        notify_jobs.append(job)

    if expired_before_notify:
        storage.upsert_jobs([j.to_dict() for j in expired_before_notify])

    notified_count = 0
    if notify_jobs:
        notify_dicts = [j.to_dict() for j in notify_jobs]
        notified = False

        if config.has_gmail:
            try:
                notifier = GmailNotifier(
                    credentials_json=config.gmail_credentials_json,
                    token_json=config.gmail_token_json,
                    sender_email=config.notification_email,
                )
                ok = notifier.send_digest(notify_dicts, to_email=config.notification_email)
                if ok:
                    fps = [j.fingerprint for j in notify_jobs]
                    storage.mark_notified(fps)
                    notified = True
                    notified_count = len(notify_jobs)
                    logger.info("Gmail digest sent: %d jobs", len(notify_jobs))
            except Exception as exc:
                logger.error("Gmail notification failed: %s", exc)

        if not notified and config.has_telegram:
            try:
                tg = TelegramNotifier(config.telegram_bot_token, config.telegram_chat_id)
                ok = tg.send_digest(notify_dicts)
                if ok:
                    fps = [j.fingerprint for j in notify_jobs]
                    storage.mark_notified(fps)
                    notified = True
                    notified_count = len(notify_jobs)
                    logger.info("Telegram digest sent: %d jobs", len(notify_jobs))
            except Exception as exc:
                logger.error("Telegram notification failed: %s", exc)

        if not notified:
            logger.warning(
                "No notification method configured or delivery failed. "
                "Set up Gmail (GMAIL_CREDENTIALS_JSON/GMAIL_TOKEN_JSON) or "
                "Telegram (TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID) to receive alerts."
            )
    else:
        logger.info("No eligible new jobs for notification (threshold=%d, max_age=%.1fh)", config.notification_min_score, config.max_posting_age_hours)

    # Refresh UAE source catalog health and persist all updates to repository storage
    storage.set_uae_sources(build_uae_source_status(storage._data.get("source_runs", [])))
    storage.save_state()

    # Summary
    duration = (datetime.now(timezone.utc) - start_time).total_seconds()
    success_count = sum(1 for r in source_results if r.success)
    fail_count = len(source_results) - success_count
    logger.info(
        "Run summary: %.1fs elapsed | %d sources OK | %d failed | %d new jobs stored | %d notifications sent",
        duration, success_count, fail_count, len(all_new_jobs), notified_count
    )


if __name__ == "__main__":
    run_collection()
