import pytest
from unittest.mock import patch, mock_open
from app.services.startup import validate_startup

def test_startup_validation_success():
    """Test that startup validation passes under standard configuration."""
    with patch("app.services.startup.ping_db", return_value=True):
        with patch("builtins.open", mock_open()):
            with patch("app.services.startup.settings") as mock_settings:
                mock_settings.log_path = "app.log"
                mock_settings.collection_interval_minutes = 15
                mock_settings.translation_provider = "google_free"
                mock_settings.summarizer_provider = "local"
                # Should not raise any exceptions
                validate_startup()

def test_startup_validation_db_failure():
    """Test that startup validation fails if database is not reachable."""
    with patch("app.services.startup.ping_db", return_value=False):
        with patch("builtins.open", mock_open()):
            with patch("app.services.startup.settings") as mock_settings:
                mock_settings.log_path = "app.log"
                with pytest.raises(RuntimeError) as exc_info:
                    validate_startup()
                assert "Database is not accessible" in str(exc_info.value)

def test_startup_validation_invalid_scheduler():
    """Test that startup validation fails on invalid scheduler config."""
    with patch("app.services.startup.ping_db", return_value=True):
        with patch("builtins.open", mock_open()):
            with patch("app.services.startup.settings") as mock_settings:
                mock_settings.collection_interval_minutes = 0
                mock_settings.log_path = "app.log"
                
                with pytest.raises(RuntimeError) as exc_info:
                    validate_startup()
                assert "COLLECTION_INTERVAL_MINUTES must be a positive integer" in str(exc_info.value)

def test_startup_validation_log_unwritable():
    """Test that startup validation fails if log path is not writable."""
    with patch("app.services.startup.ping_db", return_value=True):
        with patch("builtins.open") as mock_open_func:
            mock_open_func.side_effect = IOError("Permission denied")
            with patch("app.services.startup.settings") as mock_settings:
                mock_settings.log_path = "app.log"
                with pytest.raises(RuntimeError) as exc_info:
                    validate_startup()
                assert "is not writable" in str(exc_info.value)

def test_startup_validation_missing_deepl_key():
    """Test that startup validation fails if DeepL key is missing when required."""
    with patch("app.services.startup.ping_db", return_value=True):
        with patch("builtins.open", mock_open()):
            with patch("app.services.startup.settings") as mock_settings:
                mock_settings.log_path = "app.log"
                mock_settings.collection_interval_minutes = 15
                mock_settings.translation_provider = "deepl"
                mock_settings.deepl_api_key = ""
                
                with pytest.raises(RuntimeError) as exc_info:
                    validate_startup()
                assert "DEEPL_API_KEY must be provided" in str(exc_info.value)

def test_startup_validation_missing_gemma_key():
    """Test that startup validation fails if Gemma key is missing when required."""
    with patch("app.services.startup.ping_db", return_value=True):
        with patch("builtins.open", mock_open()):
            with patch("app.services.startup.settings") as mock_settings:
                mock_settings.log_path = "app.log"
                mock_settings.collection_interval_minutes = 15
                mock_settings.translation_provider = "google_free"
                mock_settings.summarizer_provider = "gemma"
                mock_settings.gemma_api_key = ""
                
                with pytest.raises(RuntimeError) as exc_info:
                    validate_startup()
                assert "GEMMA_API_KEY must be provided" in str(exc_info.value)
