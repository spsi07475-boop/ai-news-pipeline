"""
app/services/scheduler.py
─────────────────────────────────────────────────────────────────────
APScheduler configuration for the News Automation Pipeline.
"""

import logging
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.events import EVENT_JOB_EXECUTED, EVENT_JOB_ERROR, EVENT_JOB_MISSED
from google.cloud import firestore
from app.config import settings
from app.database import (
    get_database_runtime_status,
    get_firestore_client,
    ping_db,
    query_to_list_with_timeout,
)
from app.models import RunStatus, SchedulerLog
from app.services.maintenance import archive_old_published_articles, cleanup_old_records
from app.services.pipeline import run_pipeline
from app.services.backup import backup_firestore_to_drive, backup_firestore_to_github
from app.services.firestore_utils import model_from_doc

logger = logging.getLogger(__name__)
_listener_registered = False
_lock_acquired = False
_FIRESTORE_QUOTA_PAUSE_SECONDS = 900  # 15 minutes
_firestore_quota_pause_until: float = 0.0
_quota_pause_lock = threading.Lock()


def _is_quota_error(exc: BaseException) -> bool:
    """Return True if exc (or its cause/context) represents a Firestore 429/ResourceExhausted quota error."""
    try:
        from google.api_core import exceptions as gcp_exceptions
        quota_types: tuple[type[BaseException], ...] = (gcp_exceptions.ResourceExhausted,)
    except Exception:
        quota_types = ()

    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if quota_types and isinstance(cur, quota_types):
            return True
        name = cur.__class__.__name__.lower()
        msg = str(cur).lower()
        if (
            "resourceexhausted" in name
            or "resource_exhausted" in msg
            or "quota" in msg
            or "429" in msg
        ):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def _is_firestore_quota_paused() -> bool:
    with _quota_pause_lock:
        return time.monotonic() < _firestore_quota_pause_until


def _set_firestore_quota_pause(exc: BaseException | None = None, seconds: int = _FIRESTORE_QUOTA_PAUSE_SECONDS) -> None:
    global _firestore_quota_pause_until
    until = time.monotonic() + max(1, seconds)
    with _quota_pause_lock:
        if until > _firestore_quota_pause_until:
            _firestore_quota_pause_until = until
    if exc is not None:
        logger.error(
            "Firestore quota pause activated for %ds after quota error: %s",
            seconds,
            exc,
        )


def clear_firestore_quota_pause() -> None:
    global _firestore_quota_pause_until
    with _quota_pause_lock:
        _firestore_quota_pause_until = 0.0

scheduler = AsyncIOScheduler(
    job_defaults={
        "coalesce": True,
        "max_instances": 1,
        "misfire_grace_time": 300,
    }
)


class FileLock:
    def __init__(self, filename):
        self.filename = filename
        self.fd = None

    def acquire(self) -> bool:
        try:
            self.fd = os.open(self.filename, os.O_CREAT | os.O_RDWR)
            if os.name == 'nt':
                import msvcrt
                try:
                    msvcrt.locking(self.fd, msvcrt.LK_NBLCK, 1)
                    return True
                except OSError:
                    os.close(self.fd)
                    self.fd = None
                    return False
            else:
                import fcntl  # type: ignore
                try:
                    fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # type: ignore
                    return True
                except OSError:
                    os.close(self.fd)
                    self.fd = None
                    return False
        except Exception:
            return False

    def release(self):
        if self.fd is not None:
            try:
                if os.name == 'nt':
                    import msvcrt
                    os.lseek(self.fd, 0, 0)
                    msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl  # type: ignore
                    fcntl.flock(self.fd, fcntl.LOCK_UN)  # type: ignore
            except Exception:
                pass
            finally:
                os.close(self.fd)
                self.fd = None
                try:
                    os.remove(self.filename)
                except Exception:
                    pass

scheduler_lock = FileLock("scheduler.lock")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _detect_multiple_workers() -> bool:
    for i, arg in enumerate(sys.argv):
        if arg in ("--workers", "-w"):
            try:
                return int(sys.argv[i + 1]) > 1
            except (IndexError, ValueError):
                pass
        elif arg.startswith("--workers="):
            try:
                return int(arg.split("=")[1]) > 1
            except (IndexError, ValueError):
                pass
    return False


def _log_scheduler_event(job_id: str, status: str, message: str, scheduled_at=None):
    if _is_firestore_quota_paused():
        logger.warning(
            "Skipping Firestore scheduler_logs write for %s (%s) while quota pause is active: %s",
            job_id,
            status,
            message[:200],
        )
        return
    try:
        db = get_firestore_client()
        log_ref = db.collection("scheduler_logs").document()
        sl = SchedulerLog(
            id=log_ref.id,
            job_id=job_id,
            status=status,
            message=message[:1000],
            scheduled_at=scheduled_at
        )
        log_ref.set(sl.model_dump(exclude={"id"}))
    except Exception as e:
        if _is_quota_error(e):
            _set_firestore_quota_pause(e)
        logger.error(f"Failed to log scheduler event: {e}")


def _database_ready_for_job(job_id: str) -> bool:
    if _is_firestore_quota_paused():
        logger.warning(
            "Skipping scheduled job %s because Firestore quota pause is active.",
            job_id,
        )
        return False
    if ping_db():
        return True
    last_error = (get_database_runtime_status() or {}).get("last_error") or ""
    low_err = str(last_error).lower()
    if any(tok in low_err for tok in ("429", "quota", "resource_exhausted", "resourceexhausted")):
        _set_firestore_quota_pause(RuntimeError(last_error))
    logger.warning(
        "Skipping scheduled job %s because Firestore is not currently healthy. "
        "Check /health for the current database diagnostic.",
        job_id,
    )
    return False


def _recover_stale_pipeline_runs(db: firestore.Client) -> int:
    """Mark old running pipeline records as failed after a process crash/restart."""
    now = _utcnow()
    stale_after = timedelta(minutes=max(settings.collection_interval_minutes * 2, 60))
    recovered = 0

    try:
        docs = query_to_list_with_timeout(
            db.collection("pipeline_runs")
            .where(filter=firestore.FieldFilter("status", "==", RunStatus.RUNNING.value))
            .limit(50)
        )
    except Exception as exc:
        logger.warning("Could not inspect stale pipeline runs during scheduler startup: %s", exc)
        return 0

    for doc in docs:
        data = doc.to_dict() or {}
        started_at = _aware(data.get("started_at"))
        if not started_at or now - started_at <= stale_after:
            continue

        doc.reference.update({
            "status": RunStatus.FAILED.value,
            "finished_at": now,
            "error_message": (
                "Marked failed on scheduler startup because the service restarted "
                "while this pipeline run was still marked running."
            ),
        })
        recovered += 1

    if recovered:
        logger.warning("Recovered %d stale running pipeline run(s) after startup.", recovered)
        _log_scheduler_event(
            "news_pipeline",
            "recovered",
            f"Marked {recovered} stale running pipeline run(s) as failed after startup.",
        )
    return recovered


def _pipeline_catchup_due(db: firestore.Client) -> bool:
    """Return True when the service missed a scheduled collection window."""
    now = _utcnow()
    due_after = timedelta(minutes=max(settings.collection_interval_minutes, 1))

    try:
        docs = query_to_list_with_timeout(
            db.collection("pipeline_runs")
            .order_by("started_at", direction=firestore.Query.DESCENDING)
            .limit(10)
        )
    except Exception as exc:
        logger.warning("Could not inspect recent pipeline runs during scheduler startup: %s", exc)
        return False

    for doc in docs:
        data = doc.to_dict() or {}
        status = data.get("status")
        started_at = _aware(data.get("started_at"))

        if status == RunStatus.RUNNING.value and started_at and now - started_at <= due_after:
            logger.info("Skipping startup catch-up because a recent pipeline run is already active.")
            return False

        if status in (RunStatus.SUCCESS.value, RunStatus.PARTIAL.value):
            finished_at = _aware(data.get("finished_at")) or started_at
            return finished_at is None or now - finished_at >= due_after

    return True


def _record_job_watermark(db: firestore.Client, job_id: str, *, success: bool) -> None:
    """Persist a 1-document watermark so catch-up checks cost 1 read and survive restarts."""
    if _is_testing() or _is_firestore_quota_paused():
        return
    try:
        now = _utcnow()
        payload = {
            "job_id": job_id,
            "last_attempt_at": now,
            "last_status": "success" if success else "failed",
        }
        if success:
            payload["last_success_at"] = now
        db.collection("system_state").document(f"job_{job_id}").set(payload, merge=True)
    except Exception as exc:
        if _is_quota_error(exc):
            _set_firestore_quota_pause(exc)
        logger.warning("Could not update watermark for %s: %s", job_id, exc)


_FAILED_JOB_COOLDOWN = timedelta(hours=6)


def _job_catchup_due(db: firestore.Client, job_id: str, due_after: timedelta) -> bool:
    """Return True when a periodic job has no successful run within due_after.

    Reads a single `system_state/job_{job_id}` document (1 read total) instead of
    scanning `scheduler_logs` where frequent 15/30-min pipeline logs push daily
    backup/cleanup successes out of the query window within ~4 hours.
    """
    now = _utcnow()
    try:
        snap = db.collection("system_state").document(f"job_{job_id}").get()
        if snap.exists:
            data = snap.to_dict() or {}
            last_success = _aware(data.get("last_success_at"))
            last_attempt = _aware(data.get("last_attempt_at"))
            if last_success and (now - last_success) < due_after:
                return False
            # Avoid retry-storming daily jobs on every restart when they keep failing.
            if (
                data.get("last_status") == "failed"
                and last_attempt
                and (now - last_attempt) < _FAILED_JOB_COOLDOWN
            ):
                logger.info(
                    "Skipping catch-up for %s because last failed attempt was too recent (%s).",
                    job_id,
                    last_attempt.isoformat(),
                )
                return False
            return True
    except Exception as exc:
        logger.warning("Could not read watermark for %s: %s", job_id, exc)
        return False

    # First-time fallback before watermark exists: check recent scheduler_logs once.
    try:
        docs = query_to_list_with_timeout(
            db.collection("scheduler_logs")
            .order_by("created_at", direction=firestore.Query.DESCENDING)
            .limit(20)
        )
    except Exception as exc:
        logger.warning("Could not inspect scheduler logs for %s catch-up: %s", job_id, exc)
        return False

    for doc in docs:
        data = doc.to_dict() or {}
        if data.get("job_id") != job_id:
            continue
        status = data.get("status")
        created_at = _aware(data.get("created_at"))
        if status == "success" and created_at:
            return now - created_at >= due_after

    # No watermark and no recent log found — record an attempt cooldown when it runs.
    return True


def _has_backup_provider() -> bool:
    has_drive_backup = bool(settings.google_drive_folder_id and settings.google_drive_credentials_json)
    has_github_backup = bool(settings.github_backup_repo and settings.github_backup_token)
    return has_drive_backup or has_github_backup


def _schedule_startup_catchup() -> None:
    if _is_testing() or not _database_ready_for_job("news_pipeline_startup_check"):
        return

    db = get_firestore_client()
    _recover_stale_pipeline_runs(db)

    now = _utcnow()
    if _pipeline_catchup_due(db):
        run_date = now + timedelta(seconds=15)
        scheduler.add_job(
            _scheduled_pipeline,
            trigger="date",
            run_date=run_date,
            id="news_pipeline_startup_catchup",
            replace_existing=True,
            misfire_grace_time=300,
        )
        _log_scheduler_event(
            "news_pipeline_startup_catchup",
            "scheduled",
            "Scheduled one startup catch-up pipeline run after service restart.",
            run_date,
        )
        logger.warning("Startup catch-up pipeline run scheduled for %s.", run_date.isoformat())

    # Periodic 24h interval timers reset on every restart/redeploy, so catch up
    # overdue archive cleanup and backup jobs whenever the last success is >=24h old.
    daily_due = timedelta(hours=24)
    if _job_catchup_due(db, "database_cleanup", daily_due):
        cleanup_run_date = now + timedelta(seconds=45)
        scheduler.add_job(
            _scheduled_cleanup,
            trigger="date",
            run_date=cleanup_run_date,
            id="database_cleanup_startup_catchup",
            replace_existing=True,
            misfire_grace_time=300,
        )
        _log_scheduler_event(
            "database_cleanup_startup_catchup",
            "scheduled",
            "Scheduled startup catch-up archive & cleanup job (>=24h since last success).",
            cleanup_run_date,
        )
        logger.warning("Startup catch-up cleanup/archive scheduled for %s.", cleanup_run_date.isoformat())

    if _has_backup_provider() and _job_catchup_due(db, "database_backup", daily_due):
        backup_run_date = now + timedelta(seconds=75)
        scheduler.add_job(
            _scheduled_backup,
            trigger="date",
            run_date=backup_run_date,
            id="database_backup_startup_catchup",
            replace_existing=True,
            misfire_grace_time=300,
        )
        _log_scheduler_event(
            "database_backup_startup_catchup",
            "scheduled",
            "Scheduled startup catch-up backup job (>=24h since last success).",
            backup_run_date,
        )
        logger.warning("Startup catch-up backup scheduled for %s.", backup_run_date.isoformat())


def _scheduled_pipeline() -> None:
    logger.info("Scheduled pipeline run starting…")
    if not _database_ready_for_job("news_pipeline"):
        return
    _log_scheduler_event("news_pipeline", "started", "Scheduled run started")
    try:
        db = get_firestore_client()
        run_pipeline(db, "scheduler")
        _log_scheduler_event("news_pipeline", "success", "Scheduled run completed")
    except Exception as exc:
        if _is_quota_error(exc):
            _set_firestore_quota_pause(exc)
            logger.error("Scheduled pipeline hit Firestore quota/429: %s", exc)
        else:
            _log_scheduler_event("news_pipeline", "failed", str(exc))
        raise


def _scheduled_cleanup() -> None:
    logger.info("Scheduled database cleanup starting...")
    if not _database_ready_for_job("database_cleanup"):
        return
    _log_scheduler_event("database_cleanup", "started", "Scheduled cleanup started")
    db = get_firestore_client()
    try:
        archive_stats = archive_old_published_articles(db)
        stats = cleanup_old_records(db)
        _record_job_watermark(db, "database_cleanup", success=True)
        _log_scheduler_event(
            "database_cleanup",
            "success",
            str({"news_archive": archive_stats, "cleanup": stats}),
        )
    except Exception as exc:
        if _is_quota_error(exc):
            _set_firestore_quota_pause(exc)
            logger.error("Scheduled database cleanup hit Firestore quota/429: %s", exc)
        else:
            _record_job_watermark(db, "database_cleanup", success=False)
            _log_scheduler_event("database_cleanup", "failed", str(exc))
            logger.error("Scheduled database cleanup failed: %s", exc, exc_info=True)
        raise

def _scheduled_backup() -> None:
    logger.info("Scheduled backup starting...")
    if not _database_ready_for_job("database_backup"):
        return
    _log_scheduler_event("database_backup", "started", "Scheduled backup started")
    db = get_firestore_client()
    try:
        if settings.github_backup_repo and settings.github_backup_token:
            backup_firestore_to_github()
        elif settings.google_drive_folder_id and settings.google_drive_credentials_json:
            backup_firestore_to_drive()
        else:
            raise ValueError("No backup provider configured.")
        _record_job_watermark(db, "database_backup", success=True)
        _log_scheduler_event("database_backup", "success", "Backup completed successfully")
    except Exception as exc:
        if _is_quota_error(exc):
            _set_firestore_quota_pause(exc)
            logger.error("Scheduled backup hit Firestore quota/429: %s", exc)
        else:
            _record_job_watermark(db, "database_backup", success=False)
            _log_scheduler_event("database_backup", "failed", str(exc))
            logger.error("Scheduled backup failed: %s", exc, exc_info=True)
        raise

def _scheduler_listener(event):
    scheduled_at = getattr(event, "scheduled_run_time", None)
    if event.exception:
        _log_scheduler_event(event.job_id, "error", str(event.exception), scheduled_at)
        logger.error("Scheduler job %s failed: %s", event.job_id, event.exception)
    elif event.code == EVENT_JOB_MISSED:
        _log_scheduler_event(event.job_id, "missed", "Scheduler missed execution time", scheduled_at)
        logger.warning("Scheduler job %s missed its execution time.", event.job_id)
    else:
        _log_scheduler_event(event.job_id, "executed", "Scheduler job executed", scheduled_at)
        logger.info("Scheduler job %s executed successfully.", event.job_id)


def _is_testing() -> bool:
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    return "pytest" in sys.modules and settings.app_env != "production"


def start_scheduler() -> None:
    global _listener_registered, _lock_acquired
    
    if not settings.enable_scheduler:
        logger.info("Scheduler is disabled via ENABLE_SCHEDULER settings. Skipping startup.")
        return

    is_multi_worker = _detect_multiple_workers()
    if is_multi_worker:
        logger.warning(
            "[MULTI-WORKER WARNING] Multiple Uvicorn workers detected while scheduler is enabled! "
            "Using exclusive cross-platform file locks to prevent duplicate scheduler runs."
        )

    if not _is_testing():
        if not scheduler_lock.acquire():
            logger.info(
                "[SCHEDULER LOCKED] Scheduler lock already acquired by another worker/process. "
                "Skipping scheduler startup in process %d. Only one active worker will run cron tasks.",
                os.getpid()
            )
            return
        _lock_acquired = True
        logger.info("[SCHEDULER LOCK ACQUIRED] Exclusive scheduler lock acquired by process %d.", os.getpid())
    else:
        logger.info("[SCHEDULER BYPASSED LOCK] Running in test environment, bypassing scheduler lock.")

    if not _listener_registered:
        scheduler.add_listener(
            _scheduler_listener, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR | EVENT_JOB_MISSED
        )
        _listener_registered = True

    scheduler.add_job(
        _scheduled_pipeline,
        trigger="interval",
        minutes=settings.collection_interval_minutes,
        id="news_pipeline",
        replace_existing=True,
    )
    scheduler.add_job(
        _scheduled_cleanup,
        trigger="interval",
        hours=24,
        id="database_cleanup",
        replace_existing=True,
    )
    has_drive_backup = bool(settings.google_drive_folder_id and settings.google_drive_credentials_json)
    has_github_backup = bool(settings.github_backup_repo and settings.github_backup_token)
    
    if has_drive_backup or has_github_backup:
        scheduler.add_job(
            _scheduled_backup,
            trigger="interval",
            hours=24,
            id="database_backup",
            replace_existing=True,
        )
    else:
        logger.info("Database backup job skipped because backup settings are incomplete.")
    
    if not scheduler.running:
        scheduler.start()
        logger.info(
            "Scheduler started – pipeline every %d min.",
            settings.collection_interval_minutes,
        )
        _schedule_startup_catchup_in_background()


def _schedule_startup_catchup_in_background() -> None:
    """Run startup Firestore catch-up check off the main lifespan thread so port binding is instant."""
    if _is_testing():
        return

    def _runner() -> None:
        try:
            _schedule_startup_catchup()
        except Exception as exc:
            logger.warning("Background startup catch-up check failed: %s", exc)

    threading.Thread(
        target=_runner,
        name="scheduler-startup-catchup",
        daemon=True,
    ).start()


def shutdown_scheduler() -> None:
    global _lock_acquired
    if scheduler.running:
        scheduler.shutdown(wait=False)
        logger.info("Scheduler stopped.")
    if _lock_acquired:
        scheduler_lock.release()
        _lock_acquired = False
        logger.info("Scheduler lock released.")


def get_scheduler_status() -> dict:
    jobs = scheduler.get_jobs()
    job_info = []
    
    next_run = None
    for job in jobs:
        next_rt = getattr(job, "next_run_time", None)
        if next_rt:
            next_run = next_rt.isoformat()
        job_info.append({
            "id": job.id,
            "next_run_time": next_rt.isoformat() if next_rt else None,
            "pending": job.pending
        })
        
    last_run = None
    try:
        if not _is_testing() and not _is_firestore_quota_paused():
            db = get_firestore_client()
            docs = query_to_list_with_timeout(
                db.collection("scheduler_logs")
                .order_by("created_at", direction=firestore.Query.DESCENDING)
                .limit(1)
            )
            if docs:
                sl = model_from_doc(SchedulerLog, docs[0])
                last_run = sl.created_at.isoformat()
    except Exception:
        pass

    warnings = []
    is_multi_worker = _detect_multiple_workers()
    if settings.enable_scheduler:
        if is_multi_worker:
            warnings.append(
                "Multiple Uvicorn workers detected with ENABLE_SCHEDULER=true. "
                "Running in locked multi-process mode. Only one active worker holds the scheduler lock."
            )
        if not scheduler.running:
            if not _lock_acquired:
                warnings.append("Scheduler enabled but inactive in this worker process (lock held by another worker).")
            else:
                warnings.append("Scheduler enabled but not running due to starting issues.")
    else:
        warnings.append("Scheduler is disabled globally via ENABLE_SCHEDULER=false.")

    return {
        "scheduler_enabled": settings.enable_scheduler,
        "running": scheduler.running,
        "jobs": job_info,
        "next_run_time": next_run,
        "last_run_time": last_run,
        "configuration_warnings": warnings
    }
