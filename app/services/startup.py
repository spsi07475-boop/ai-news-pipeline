"""
app/services/startup.py
─────────────────────────────────────────────────────────────────────
Production startup validation for News Ingestion Pipeline.
"""

import logging
from app.config import settings

logger = logging.getLogger(__name__)


def _has_value(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_placeholder(value: str) -> bool:
    return value.strip().lower() in {
        "change_this_in_production",
        "your_api_key_here",
        "replace_me",
    }


def _is_weak_default_password(value: str) -> bool:
    stripped = value.strip()
    return len(stripped) < 8 or stripped.lower() in {
        "demo",
        "demo123",
        "admin",
        "admin123",
        "password",
        "12345678",
    }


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
    # Render requires the app to bind its port quickly. Firestore checks can
    # block on external IAM/quota/network state, so /health performs them
    # after startup instead of making the deploy fail before the port opens.
    logger.info("[STARTUP VALIDATION] Database connectivity: deferred to /health")

    # 3. Scheduler Configuration Check
    if settings.collection_interval_minutes <= 0:
        err_msg = f"Startup failed: COLLECTION_INTERVAL_MINUTES must be a positive integer. Got: {settings.collection_interval_minutes}"
        logger.critical(err_msg)
        raise RuntimeError(err_msg)
    logger.info("[STARTUP VALIDATION] Scheduler configuration: OK")

    # 4. Production API exposure checks
    if settings.debug:
        err_msg = "Startup failed: DEBUG must be false when APP_ENV=production"
        logger.critical(err_msg)
        raise RuntimeError(err_msg)

    admin_auth_required = getattr(settings, "admin_auth_required", False) is True

    if admin_auth_required and (
        not _has_value(settings.api_key)
        or _is_placeholder(settings.api_key)
        or len(settings.api_key.strip()) < 16
    ):
        err_msg = "Startup failed: API_KEY must be set to a strong non-placeholder value (>=16 chars) in production"
        logger.critical(err_msg)
        raise RuntimeError(err_msg)

    if admin_auth_required and not _has_value(settings.admin_username):
        err_msg = "Startup failed: ADMIN_USERNAME must be set in production"
        logger.critical(err_msg)
        raise RuntimeError(err_msg)

    if admin_auth_required and (
        not _has_value(settings.admin_password) or _is_placeholder(settings.admin_password)
    ):
        err_msg = "Startup failed: ADMIN_PASSWORD must be set to a non-placeholder value in production"
        logger.critical(err_msg)
        raise RuntimeError(err_msg)
    if admin_auth_required and _is_weak_default_password(settings.admin_password):
        logger.warning(
            "[STARTUP VALIDATION] ADMIN_PASSWORD is using a weak/default value (allowed for initial bootstrap). "
            "Change it from Admin -> Security as soon as possible."
        )

    if not _has_value(settings.admin_session_secret):
        logger.warning(
            "[STARTUP VALIDATION] ADMIN_SESSION_SECRET is not set; using a domain-separated key derived from API_KEY. "
            "Set a distinct ADMIN_SESSION_SECRET in Render for full secret separation."
        )
    elif _is_placeholder(settings.admin_session_secret) or len(settings.admin_session_secret.strip()) < 16:
        err_msg = "Startup failed: ADMIN_SESSION_SECRET must be a strong non-placeholder value (>=16 chars)"
        logger.critical(err_msg)
        raise RuntimeError(err_msg)

    session_secret = settings.admin_session_secret or settings.api_key
    if admin_auth_required and (
        not _has_value(session_secret) or _is_placeholder(session_secret)
    ):
        err_msg = "Startup failed: ADMIN_SESSION_SECRET or API_KEY must provide a non-placeholder signing secret"
        logger.critical(err_msg)
        raise RuntimeError(err_msg)

    cors_origins = settings.cors_origin_list
    logger.info("[STARTUP VALIDATION] CORS_ORIGINS configured: '%s' (parsed: %s)", settings.cors_origins, cors_origins)
    if not cors_origins or "*" in cors_origins:
        err_msg = f"Startup failed: CORS_ORIGINS must list explicit frontend origins in production. Received: '{settings.cors_origins}'"
        logger.critical(err_msg)
        raise RuntimeError(err_msg)
    logger.info("[STARTUP VALIDATION] API protection and CORS: OK")

    # 5. Environment Variables Validation (AI Credentials)
    # Check translation credentials
    if settings.translation_provider == "deepl" and not _has_value(settings.deepl_api_key):
        err_msg = "Startup failed: DEEPL_API_KEY must be provided when TRANSLATION_PROVIDER=deepl"
        logger.critical(err_msg)
        raise RuntimeError(err_msg)
    elif settings.translation_provider == "openai" and not _has_value(settings.openai_api_key):
        err_msg = "Startup failed: OPENAI_API_KEY must be provided when TRANSLATION_PROVIDER=openai"
        logger.critical(err_msg)
        raise RuntimeError(err_msg)

    # Check summarization credentials
    if settings.summarizer_provider == "gemma" and not (
        _has_value(settings.gemma_api_key) or _has_value(settings.groq_api_key)
    ):
        err_msg = (
            "Startup failed: GEMMA_API_KEY must be provided when SUMMARIZER_PROVIDER=gemma "
            "(GROQ_API_KEY is also accepted)."
        )
        logger.critical(err_msg)
        raise RuntimeError(err_msg)
    elif settings.summarizer_provider == "openai" and not _has_value(settings.openai_api_key):
        err_msg = "Startup failed: OPENAI_API_KEY must be provided when SUMMARIZER_PROVIDER=openai"
        logger.critical(err_msg)
        raise RuntimeError(err_msg)

    logger.info("[STARTUP VALIDATION] Environment credentials: OK")
    logger.info("[STARTUP VALIDATION] All production checks PASSED.")
