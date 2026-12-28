import logging
from unittest.mock import MagicMock, patch

import httpx
import pytest

from app.config import settings
from app.services.summarizer import (
    clear_summarizer_cooldown,
    get_summarizer_health,
    summarize_text,
)
from app.services.translator import (
    TranslationError,
    clear_translator_cooldowns,
    get_translator_health,
    translate_to_english,
)


@pytest.fixture(autouse=True)
def _reset_external_api_cooldowns():
    clear_summarizer_cooldown()
    clear_translator_cooldowns()
    yield
    clear_summarizer_cooldown()
    clear_translator_cooldowns()


SAMPLE_TEXT = (
    "Bengaluru city planners unveiled a comprehensive public transit expansion across major arterial corridors today. "
    "Officials confirmed that new electric bus depots and suburban rail links will begin phased operations later this year. "
    "Commuters welcomed the move, noting that travel times across the metropolitan area have increased steadily."
)


class _FakeAuthError(Exception):
    def __init__(self, status_code: int = 401):
        super().__init__(f"Error code: {status_code} - Invalid API Key")
        self.status_code = status_code


class _FakeRateLimitError(Exception):
    status_code = 429


def test_summarizer_401_trips_1h_circuit_breaker_and_uses_max_retries_zero(monkeypatch, caplog):
    monkeypatch.setattr(settings, "summarizer_provider", "gemma")
    monkeypatch.setattr(settings, "groq_api_key", "gsk_invalid")

    init_kwargs = {}
    create_calls = {"count": 0}

    class FakeCompletions:
        def create(self, **kwargs):
            create_calls["count"] += 1
            raise _FakeAuthError(401)

    class FakeClient:
        def __init__(self, **kwargs):
            init_kwargs.update(kwargs)
            self.chat = MagicMock(completions=FakeCompletions())

    with patch("openai.OpenAI", FakeClient):
        with caplog.at_level(logging.ERROR, logger="app.services.summarizer"):
            summary1, _ = summarize_text(SAMPLE_TEXT)
            summary2, _ = summarize_text(SAMPLE_TEXT)

    assert init_kwargs.get("max_retries") == 0
    assert create_calls["count"] == 1
    assert summary1
    assert summary2 == summary1

    health = get_summarizer_health()
    assert health["status"] == "degraded"
    assert health["cooldown_active"] is True
    assert 3500 <= health["cooldown_remaining_seconds"] <= 3600
    assert "401" in (health["last_error"] or "")

    auth_logs = [r for r in caplog.records if "SUMMARIZER AUTH ERROR" in r.message]
    assert len(auth_logs) == 1

    clear_summarizer_cooldown()
    assert get_summarizer_health()["status"] == "ok"


def test_summarizer_403_trips_1h_circuit_breaker(monkeypatch):
    monkeypatch.setattr(settings, "summarizer_provider", "gemma")
    monkeypatch.setattr(settings, "groq_api_key", "gsk_forbidden")

    create_calls = {"count": 0}

    class FakeCompletions:
        def create(self, **kwargs):
            create_calls["count"] += 1
            raise _FakeAuthError(403)

    class FakeClient:
        def __init__(self, **kwargs):
            self.chat = MagicMock(completions=FakeCompletions())

    with patch("openai.OpenAI", FakeClient):
        summary, _ = summarize_text(SAMPLE_TEXT)
        summarize_text(SAMPLE_TEXT)

    assert summary
    assert create_calls["count"] == 1
    health = get_summarizer_health()
    assert health["cooldown_active"] is True
    assert 3500 <= health["cooldown_remaining_seconds"] <= 3600


def test_summarizer_429_trips_10m_circuit_breaker(monkeypatch):
    monkeypatch.setattr(settings, "summarizer_provider", "gemma")
    monkeypatch.setattr(settings, "groq_api_key", "gsk_ratelimited")

    create_calls = {"count": 0}

    class FakeCompletions:
        def create(self, **kwargs):
            create_calls["count"] += 1
            raise _FakeRateLimitError("429 Too Many Requests")

    class FakeClient:
        def __init__(self, **kwargs):
            self.chat = MagicMock(completions=FakeCompletions())

    with patch("openai.OpenAI", FakeClient):
        summary, _ = summarize_text(SAMPLE_TEXT)
        summarize_text(SAMPLE_TEXT)

    assert summary
    assert create_calls["count"] == 1
    health = get_summarizer_health()
    assert health["status"] == "degraded"
    assert health["cooldown_active"] is True
    assert 500 <= health["cooldown_remaining_seconds"] <= 600


def test_translator_deepl_403_then_google_429_health_reporting(monkeypatch):
    monkeypatch.setattr(settings, "translation_provider", "deepl")
    monkeypatch.setattr(settings, "deepl_api_key", "bad-key:fx")

    def fake_post(url, **kwargs):
        req = httpx.Request("POST", url)
        status = 403 if "deepl.com" in url else 429
        resp = httpx.Response(status, request=req)
        mock = MagicMock()
        mock.raise_for_status.side_effect = httpx.HTTPStatusError(
            f"HTTP {status}", request=req, response=resp
        )
        return mock

    with patch("httpx.post", side_effect=fake_post):
        with pytest.raises(TranslationError):
            translate_to_english("ಕನ್ನಡ ಸುದ್ದಿ ವರದಿ", source_lang="kn")

    health = get_translator_health()
    assert health["status"] == "degraded"
    assert health["cooldowns"]["deepl"]["cooldown_active"] is True
    assert health["cooldowns"]["google_free"]["cooldown_active"] is True

    clear_translator_cooldowns()
    assert get_translator_health()["status"] == "ok"
