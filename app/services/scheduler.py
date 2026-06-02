"""
app/services/scheduler.py
─────────────────────────────────────────────────────────────────────
APScheduler configuration for the News Automation Pipeline.
"""

import logging
import os
import sys
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.events import EVENT_JOB_EXECUTED, EVENT_JOB_ERROR, EVENT_JOB_MISSED
from app.config import settings
from app.database import SessionLocal
from app.models import SchedulerLog
from app.services.maintenance import cleanup_old_records
from app.services.pipeline import run_pipeline

logger = logging.getLogger(__name__)
_listener_registered = False
_lock_acquired = False

# Create the scheduler with job defaults for production stability
scheduler = AsyncIOScheduler(
    job_defaults={
        "coalesce": True,
        "max_instances": 1,
        "misfire_grace_time": 300,
    }
)


# Cross-platform FileLock to prevent duplicate scheduler runs in multi-process/multi-worker setups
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
                import fcntl
                try:
                    fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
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
                    import fcntl
                    fcntl.flock(self.fd, fcntl.LOCK_UN)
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


def _detect_multiple_workers() -> bool:
    """Helper to detect if uvicorn is launched with multiple workers."""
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


def _scheduled_pipeline() -> None:
    """Synchronous wrapper called by APScheduler in a thread pool."""
    logger.info("Scheduled pipeline run starting…")
    db = SessionLocal()
    try:
        db.add(SchedulerLog(job_id="news_pipeline", status="started", message="Scheduled run started"))
        db.commit()
        run_pipeline(db, triggered_by="scheduler")
        db.add(SchedulerLog(job_id="news_pipeline", status="success", message="Scheduled run completed"))
        db.commit()
    except Exception as exc:
        db.rollback()
        db.add(SchedulerLog(job_id="news_pipeline", status="failed", message=str(exc)[:1000]))
        db.commit()
        raise
    finally:
        db.close()


def _scheduled_cleanup() -> None:
    """Run retention cleanup from APScheduler."""
    logger.info("Scheduled database cleanup starting...")
    db = SessionLocal()
    try:
        db.add(
            SchedulerLog(
                job_id="database_cleanup",
                status="started",
                message="Scheduled cleanup started",
            )
        )
        db.commit()
        stats = cleanup_old_records(db)
        db.add(
            SchedulerLog(
                job_id="database_cleanup",
                status="success",
                message=str(stats)[:1000],
            )
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        db.add(
            SchedulerLog(
                job_id="database_cleanup",
                status="failed",
                message=str(exc)[:1000],
            )
        )
        db.commit()
        logger.error("Scheduled database cleanup failed: %s", exc, exc_info=True)
        raise
    finally:
        db.close()


def _scheduler_listener(event):
    db = SessionLocal()
    try:
        scheduled_at = getattr(event, "scheduled_run_time", None)
        if event.exception:
            db.add(SchedulerLog(job_id=event.job_id, status="error", message=str(event.exception)[:1000], scheduled_at=scheduled_at))
        elif event.code == EVENT_JOB_MISSED:
            db.add(SchedulerLog(job_id=event.job_id, status="missed", message="Scheduler missed execution time", scheduled_at=scheduled_at))
        else:
            db.add(SchedulerLog(job_id=event.job_id, status="executed", message="Scheduler job executed", scheduled_at=scheduled_at))
        db.commit()
    finally:
        db.close()
    if event.exception:
        logger.error("Scheduler job %s failed: %s", event.job_id, event.exception)
    elif event.code == EVENT_JOB_MISSED:
        logger.warning("Scheduler job %s missed its execution time.", event.job_id)
    else:
        logger.info("Scheduler job %s executed successfully.", event.job_id)


def _is_testing() -> bool:
    """Check if the current process is running tests."""
    return "pytest" in sys.modules or "unittest" in sys.modules


def start_scheduler() -> None:
    """Start the APScheduler with predefined jobs."""
    global _listener_registered, _lock_acquired
    
    # 1. Check configuration flag
    if not settings.enable_scheduler:
        logger.info("Scheduler is disabled via ENABLE_SCHEDULER settings. Skipping startup.")
        return

    # 2. Check for multiple workers and log warning
    is_multi_worker = _detect_multiple_workers()
    if is_multi_worker:
        logger.warning(
            "[MULTI-WORKER WARNING] Multiple Uvicorn workers detected while scheduler is enabled! "
            "Using exclusive cross-platform file locks to prevent duplicate scheduler runs."
        )

    # 3. Attempt to acquire exclusive scheduler run lock (skip if testing)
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
    
    if not scheduler.running:
        scheduler.start()
        logger.info(
            "Scheduler started – pipeline every %d min.",
            settings.collection_interval_minutes,
        )


def shutdown_scheduler() -> None:
    """Safely shut down the APScheduler."""
    global _lock_acquired
    if scheduler.running:
        scheduler.shutdown(wait=False)
        logger.info("Scheduler stopped.")
    if _lock_acquired:
        scheduler_lock.release()
        _lock_acquired = False
        logger.info("Scheduler lock released.")


def get_scheduler_status() -> dict:
    """Returns the current detailed status of the scheduler."""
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
        
    # Get last run time from DB logs
    last_run = None
    db = SessionLocal()
    try:
        latest_log = db.query(SchedulerLog).order_by(SchedulerLog.id.desc()).first()
        if latest_log:
            last_run = latest_log.created_at.isoformat()
    except Exception:
        pass
    finally:
        db.close()

    # Generate warnings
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
