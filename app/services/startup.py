"""
app/services/startup.py
─────────────────────────────────────────────────────────────────────
Production startup validation for News Ingestion Pipeline.
"""

import logging
import os
from app.config import settings
from app.database import ping_db

logger = logging.getLogger(__name__)

def validate_startup() -> None:
    """
    Run crucial startup validation checks.
    Raises RuntimeError on critical configuration/connectivity failures.
    """
    logger.info("Running production startup validation checks…")

    # 1. Writable Log Location Check
    log_path = settings.log_path
    try:
        # Test if we can open/append to the log file
        with open(log_path, "a", encoding="utf-8") as f:
            f.write("")
        logger.info("[STARTUP VALIDATION] Writable log location: OK (%s)", log_path)
    except Exception as exc:
        err_msg = f"Startup failed: Log location '{log_path}' is not writable. Error: {exc}"
        logger.critical(err_msg)
        raise RuntimeError(err_msg) from exc

    # 2. Database Accessibility Check
    try:
        db_ok = ping_db()
        if not db_ok:
            raise RuntimeError("Database ping failed returned False.")
        logger.info("[STARTUP VALIDATION] Database connectivity: OK")
    except Exception as exc:
        err_msg = f"Startup failed: Database is not accessible. Error: {exc}"
        logger.critical(err_msg)
        raise RuntimeError(err_msg) from exc

    # 3. Scheduler Configuration Check
    if settings.collection_interval_minutes <= 0:
        err_msg = f"Startup failed: COLLECTION_INTERVAL_MINUTES must be a positive integer. Got: {settings.collection_interval_minutes}"
        logger.critical(err_msg)
        raise RuntimeError(err_msg)
    logger.info("[STARTUP VALIDATION] Scheduler configuration: OK")

    # 4. Environment Variables Validation (AI Credentials)
    # Check translation credentials
    if settings.translation_provider == "deepl" and not settings.deepl_api_key:
        err_msg = "Startup failed: DEEPL_API_KEY must be provided when TRANSLATION_PROVIDER=deepl"
        logger.critical(err_msg)
        raise RuntimeError(err_msg)
    elif settings.translation_provider == "openai" and not settings.openai_api_key:
        err_msg = "Startup failed: OPENAI_API_KEY must be provided when TRANSLATION_PROVIDER=openai"
        logger.critical(err_msg)
        raise RuntimeError(err_msg)

    # Check summarization credentials
    if settings.summarizer_provider == "gemma" and not settings.gemma_api_key:
        err_msg = "Startup failed: GEMMA_API_KEY must be provided when SUMMARIZER_PROVIDER=gemma"
        logger.critical(err_msg)
        raise RuntimeError(err_msg)
    elif settings.summarizer_provider == "openai" and not settings.openai_api_key:
        err_msg = "Startup failed: OPENAI_API_KEY must be provided when SUMMARIZER_PROVIDER=openai"
        logger.critical(err_msg)
        raise RuntimeError(err_msg)

    logger.info("[STARTUP VALIDATION] Environment credentials: OK")
    logger.info("[STARTUP VALIDATION] All production checks PASSED.")
