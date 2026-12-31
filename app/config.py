"""
app/config.py
─────────────────────────────────────────────────────────────────────
Centralised settings loaded from the .env file via pydantic-settings.
"""

from functools import lru_cache
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


DEFAULT_APP_CORS_ORIGINS = (
    "https://localhost",
    "capacitor://localhost",
    "ionic://localhost",
)

DEV_APP_CORS_ORIGINS = (
    "http://localhost",
    "http://localhost:4173",
    "http://localhost:4174",
    "http://127.0.0.1:4173",
    "http://127.0.0.1:4174",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:4293",
    "http://localhost:4294",
    "http://127.0.0.1:4293",
    "http://127.0.0.1:4294",
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Application ────────────────────────────────────────────────
    app_name: str = "News Automation API"
    app_env: Literal["development", "production"] = "development"
    debug: bool = False
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    log_path: str = "app.log"

    # ── Firebase ───────────────────────────────────────────────────
    firebase_project_id: str = ""
    firebase_private_key: str = ""
    firebase_client_email: str = ""
    firestore_health_timeout_seconds: float = 4.0
    firestore_health_cache_seconds: int = 300

    # ── Google Drive ───────────────────────────────────────────────
    google_drive_folder_id: str = ""
    google_drive_credentials_json: str = ""

    # ── GitHub Backups ─────────────────────────────────────────────
    github_backup_repo: str = ""
    github_backup_token: str = ""
    github_backup_branch: str = "main"

    # ── News Collection ────────────────────────────────────────────
    enable_scheduler: bool = True
    collection_interval_minutes: int = 30
    max_articles_per_source: int = 20
    max_articles_per_run: int = 30
    semantic_dedup_threshold: float = 0.35
    public_news_cache_ttl_seconds: int = 1800
    public_news_stale_cache_seconds: int = 604800
    public_news_cache_path: str = "/tmp/ai_news_public_cache.json"
    public_news_window_days: int = 3
    public_news_query_limit: int = 120
    news_timezone: str = "Asia/Kolkata"

    # ── Translation ────────────────────────────────────────────────
    translation_provider: Literal["auto", "deepl", "openai", "groq", "google_free"] = "auto"
    deepl_api_key: str = ""

    # ── AI Processing & Summarisation ──────────────────────────────
    summarizer_provider: Literal["gemma", "openai", "local"] = "gemma"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"

    # Gemma specifics (can be Groq, Google, or local Ollama URL)
    groq_api_key: str = ""
    gemma_api_key: str = ""
    gemma_api_base: str = (
        "https://api.groq.com/openai/v1"  # Defaulting to Groq for fast Gemma
    )
    gemma_model: str = "llama-3.1-8b-instant"

    summary_max_words: int = 80

    # ── Notifications ──────────────────────────────────────────────
    auto_push_breaking: bool = True
    breaking_push_cooldown_seconds: int = 1800
    breaking_push_max_per_hour: int = 3

    # ── API ────────────────────────────────────────────────────────
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    api_key: str = ""
    cors_origins: str = ""
    admin_auth_required: bool = True
    admin_username: str = "demo"
    admin_password: str = "demo123"
    admin_session_secret: str = ""
    admin_session_minutes: int = 480


    # ── Derived helpers ────────────────────────────────────────────
    @field_validator("log_level", mode="before")
    @classmethod
    def upper_log_level(cls, v: str) -> str:
        return v.upper()

    @property
    def cors_origin_list(self) -> list[str]:
        origins = [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]
        defaults = (
            DEFAULT_APP_CORS_ORIGINS
            if self.app_env == "production"
            else (*DEFAULT_APP_CORS_ORIGINS, *DEV_APP_CORS_ORIGINS)
        )
        for origin in defaults:
            if origin not in origins:
                origins.append(origin)
        return origins


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings: Settings = get_settings()
