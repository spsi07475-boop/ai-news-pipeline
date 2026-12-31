import pytest
from unittest.mock import patch, mock_open
from app.services.startup import validate_startup

def test_startup_validation_success():
    """Test that startup validation passes under standard configuration."""
    with patch("builtins.open", mock_open()):
        with patch("app.services.startup.settings") as mock_settings:
            mock_settings.log_path = "app.log"
            mock_settings.collection_interval_minutes = 15
            mock_settings.debug = False
            mock_settings.api_key = "test-production-key"
            mock_settings.admin_username = "admin"
            mock_settings.admin_password = "test-admin-password"
            mock_settings.admin_session_secret = "test-session-secret"
            mock_settings.cors_origin_list = ["https://example.com"]
            mock_settings.translation_provider = "google_free"
            mock_settings.summarizer_provider = "local"
            # Should not raise any exceptions
            validate_startup()

def test_startup_validation_defers_database_check():
    """Test that startup validation does not block deploys on database checks."""
    with patch("builtins.open", mock_open()):
        with patch("app.services.startup.settings") as mock_settings:
            mock_settings.log_path = "app.log"
            mock_settings.collection_interval_minutes = 15
            mock_settings.debug = False
            mock_settings.api_key = "test-production-key"
            mock_settings.admin_username = "admin"
            mock_settings.admin_password = "test-admin-password"
            mock_settings.admin_session_secret = "test-session-secret"
            mock_settings.cors_origin_list = ["https://example.com"]
            mock_settings.translation_provider = "google_free"
            mock_settings.summarizer_provider = "local"
            validate_startup()

def test_startup_validation_invalid_scheduler():
    """Test that startup validation fails on invalid scheduler config."""
    with patch("builtins.open", mock_open()):
        with patch("app.services.startup.settings") as mock_settings:
            mock_settings.collection_interval_minutes = 0
            mock_settings.log_path = "app.log"
            mock_settings.debug = False
            mock_settings.api_key = "test-production-key"
            mock_settings.admin_username = "admin"
            mock_settings.admin_password = "test-admin-password"
            mock_settings.admin_session_secret = "test-session-secret"
            mock_settings.cors_origin_list = ["https://example.com"]
            
            with pytest.raises(RuntimeError) as exc_info:
                validate_startup()
            assert "COLLECTION_INTERVAL_MINUTES must be a positive integer" in str(exc_info.value)

def test_startup_validation_log_unwritable():
    """Test that startup validation fails if log path is not writable."""
    with patch("builtins.open") as mock_open_func:
        mock_open_func.side_effect = IOError("Permission denied")
        with patch("app.services.startup.settings") as mock_settings:
            mock_settings.log_path = "app.log"
            with pytest.raises(RuntimeError) as exc_info:
                validate_startup()
            assert "is not writable" in str(exc_info.value)

def test_startup_validation_rejects_debug_in_production():
    """Test that production startup fails if DEBUG is enabled."""
    with patch("builtins.open", mock_open()):
        with patch("app.services.startup.settings") as mock_settings:
            mock_settings.log_path = "app.log"
            mock_settings.collection_interval_minutes = 15
            mock_settings.debug = True
            mock_settings.api_key = "test-production-key"
            mock_settings.admin_username = "admin"
            mock_settings.admin_password = "test-admin-password"
            mock_settings.admin_session_secret = "test-session-secret"
            mock_settings.cors_origin_list = ["https://example.com"]

            with pytest.raises(RuntimeError) as exc_info:
                validate_startup()
            assert "DEBUG must be false" in str(exc_info.value)

def test_startup_validation_requires_api_key():
    """Test that production startup fails without a real admin API key."""
    with patch("builtins.open", mock_open()):
        with patch("app.services.startup.settings") as mock_settings:
            mock_settings.log_path = "app.log"
            mock_settings.collection_interval_minutes = 15
            mock_settings.debug = False
            mock_settings.admin_auth_required = True
            mock_settings.api_key = "change_this_in_production"
            mock_settings.admin_username = "admin"
            mock_settings.admin_password = "test-admin-password"
            mock_settings.admin_session_secret = "test-session-secret"
            mock_settings.cors_origin_list = ["https://example.com"]

            with pytest.raises(RuntimeError) as exc_info:
                validate_startup()
            assert "API_KEY must be set" in str(exc_info.value)


def test_startup_validation_uses_api_key_for_session_signing():
    """Existing Render services may safely derive a signing key from a strong API key."""
    with patch("builtins.open", mock_open()):
        with patch("app.services.startup.settings") as mock_settings:
            mock_settings.log_path = "app.log"
            mock_settings.collection_interval_minutes = 15
            mock_settings.debug = False
            mock_settings.admin_auth_required = True
            mock_settings.api_key = "strong-server-side-api-key"
            mock_settings.admin_username = "owner"
            mock_settings.admin_password = "StrongTestPassword!9"
            mock_settings.admin_session_secret = ""
            mock_settings.cors_origin_list = ["https://example.com"]
            mock_settings.translation_provider = "google_free"
            mock_settings.summarizer_provider = "local"

            validate_startup()


def test_startup_validation_rejects_default_demo_password():
    """Production startup must reject weak default credentials."""
    with patch("builtins.open", mock_open()):
        with patch("app.services.startup.settings") as mock_settings:
            mock_settings.log_path = "app.log"
            mock_settings.collection_interval_minutes = 15
            mock_settings.debug = False
            mock_settings.admin_auth_required = True
            mock_settings.api_key = "strong-server-side-api-key"
            mock_settings.admin_username = "demo"
            mock_settings.admin_password = "demo123"
            mock_settings.admin_session_secret = "strong-session-secret-key"
            mock_settings.cors_origin_list = ["https://example.com"]
            mock_settings.translation_provider = "google_free"
            mock_settings.summarizer_provider = "local"

            with pytest.raises(RuntimeError) as exc_info:
                validate_startup()
            assert "ADMIN_PASSWORD" in str(exc_info.value)

def test_startup_validation_requires_explicit_cors_origins():
    """Test that production startup fails without explicit CORS origins."""
    with patch("builtins.open", mock_open()):
        with patch("app.services.startup.settings") as mock_settings:
            mock_settings.log_path = "app.log"
            mock_settings.collection_interval_minutes = 15
            mock_settings.debug = False
            mock_settings.api_key = "test-production-key"
            mock_settings.admin_username = "admin"
            mock_settings.admin_password = "test-admin-password"
            mock_settings.admin_session_secret = "test-session-secret"
            mock_settings.cors_origin_list = ["*"]

            with pytest.raises(RuntimeError) as exc_info:
                validate_startup()
            assert "CORS_ORIGINS must list explicit frontend origins" in str(exc_info.value)

def test_startup_validation_missing_deepl_key():
    """Test that startup validation fails if DeepL key is missing when required."""
    with patch("builtins.open", mock_open()):
        with patch("app.services.startup.settings") as mock_settings:
            mock_settings.log_path = "app.log"
            mock_settings.collection_interval_minutes = 15
            mock_settings.debug = False
            mock_settings.api_key = "test-production-key"
            mock_settings.admin_username = "admin"
            mock_settings.admin_password = "test-admin-password"
            mock_settings.admin_session_secret = "test-session-secret"
            mock_settings.cors_origin_list = ["https://example.com"]
            mock_settings.translation_provider = "deepl"
            mock_settings.deepl_api_key = ""
            
            with pytest.raises(RuntimeError) as exc_info:
                validate_startup()
            assert "DEEPL_API_KEY must be provided" in str(exc_info.value)

def test_startup_validation_missing_gemma_key():
    """Test that startup validation fails if Gemma key is missing when required."""
    with patch("builtins.open", mock_open()):
        with patch("app.services.startup.settings") as mock_settings:
            mock_settings.log_path = "app.log"
            mock_settings.collection_interval_minutes = 15
            mock_settings.debug = False
            mock_settings.api_key = "test-production-key"
            mock_settings.admin_username = "admin"
            mock_settings.admin_password = "test-admin-password"
            mock_settings.admin_session_secret = "test-session-secret"
            mock_settings.cors_origin_list = ["https://example.com"]
            mock_settings.translation_provider = "google_free"
            mock_settings.summarizer_provider = "gemma"
            mock_settings.gemma_api_key = ""
            mock_settings.groq_api_key = ""
            
            with pytest.raises(RuntimeError) as exc_info:
                validate_startup()
            assert "GEMMA_API_KEY must be provided" in str(exc_info.value)
