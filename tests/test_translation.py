import pytest
from unittest.mock import patch, MagicMock
import httpx

from app.services.translator import chunk_text, translate_to_english, TranslationError
from app.services.pipeline import _process_article
from app.models import NewsArticle, ArticleStatus





def test_chunk_text_empty():
    assert chunk_text("") == []
    assert chunk_text(None) == []


def test_chunk_text_small():
    text = "Short text under 1000 characters."
    chunks = chunk_text(text)
    assert len(chunks) == 1
    assert chunks[0] == text


def test_chunk_text_large_and_boundaries():
    # Construct a string where we have spaces around index 1200
    words = ["word" for _ in range(300)]  # 1200 chars
    text = " ".join(words) + " " + "rest of the text"
    assert len(text) > 1500
    
    chunks = chunk_text(text)
    assert len(chunks) >= 2
    for chunk in chunks:
        assert len(chunk) <= 1500
        # Ensure chunks don't cut words arbitrarily if boundaries are available
        assert chunk[-1] in (" ", ".", "!", "?", "।", ";") or len(chunk) < 1500


def test_chunk_text_very_large_10k():
    # 12,000 characters article
    kannada_sentence = "ಕನ್ನಡ ಸುದ್ದಿ ಲೇಖನ ಮತ್ತು ಮಾಹಿತಿ ತಂತ್ರಜ್ಞಾನದ ಪ್ರಗತಿ. "  # ~50 chars
    text = kannada_sentence * 240
    assert len(text) > 10000
    
    chunks = chunk_text(text)
    assert len(chunks) >= 8
    for idx, chunk in enumerate(chunks):
        if idx == len(chunks) - 1:
            assert len(chunk) <= 1500
        else:
            assert 1000 <= len(chunk) <= 1500


@patch("httpx.post")
def test_translate_google_free_post_and_retry(mock_post, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "translation_provider", "google_free")
    # Mock successful response on 3rd attempt
    resp_mock_fail = MagicMock()
    resp_mock_fail.raise_for_status.side_effect = httpx.HTTPStatusError("Bad Request", request=MagicMock(), response=MagicMock())
    
    resp_mock_ok = MagicMock()
    resp_mock_ok.json.return_value = [[["Translated Chunk text", "original text", None, None, 3]]]
    
    # 2 failures, then 1 success
    mock_post.side_effect = [resp_mock_fail, resp_mock_fail, resp_mock_ok]
    
    with patch("time.sleep", return_value=None):
        text = "ಕನ್ನಡ ಲೇಖನ"
        translated, provider = translate_to_english(text, source_lang="kn")
        
        assert translated == "Translated Chunk text"
        assert provider == "google_free"
        assert mock_post.call_count == 3
        
        # Verify it used POST and correct parameters/data
        called_args, called_kwargs = mock_post.call_args
        assert called_args[0] == "https://translate.googleapis.com/translate_a/single"
        assert called_kwargs["params"]["sl"] == "kn"
        assert called_kwargs["data"]["q"] == text


@patch("httpx.post")
def test_translate_fails_after_3_attempts(mock_post):
    resp_mock_fail = MagicMock()
    resp_mock_fail.raise_for_status.side_effect = httpx.HTTPStatusError("Bad Request", request=MagicMock(), response=MagicMock())
    mock_post.return_value = resp_mock_fail
    
    with patch("time.sleep", return_value=None):
        with pytest.raises(TranslationError):
            translate_to_english("ಕನ್ನಡ ಲೇಖನ", source_lang="kn")


@patch("app.services.translator.translate_to_english")
def test_pipeline_translates_kannada_to_english(mock_translate, db):
    mock_translate.return_value = ("Translated text", "mock_provider")
    from app.models import NewsSource
    # Setup test source
    source = NewsSource(name="Test Source", domain="testtrans.com", feed_url="http://testtrans.com")
    db.add(source)
    db.flush()

    raw_article = {
        "source_id": source.id,
        "original_url": "https://testtrans.com/failed-translation",
        "raw_title": "ಕನ್ನಡ ಲೇಖನ ಶೀರ್ಷಿಕೆ",
        "raw_content": "ಇದು ಕನ್ನಡ ಸುದ್ದಿ ಲೇಖನದ ವಿಷಯ. ಕನ್ನಡ ಪಠ್ಯವನ್ನು ಇಂಗ್ಲಿಷ್ ಭಾಷೆಗೆ ಅನುವಾದಿಸಬಾರದು ಮತ್ತು ಮೂಲ ರೂಪದಲ್ಲೇ ಉಳಿಸಬೇಕು.",
        "raw_language": "kn"
    }

    stats = {}
    _process_article(db, raw_article, stats)

    saved_article = db.query(NewsArticle).filter_by(original_url="https://testtrans.com/failed-translation").first()
    assert saved_article is not None
    assert saved_article.status == ArticleStatus.PUBLISHED
    assert saved_article.original_language == "kn"
    assert saved_article.title_en == "Translated text"
    assert saved_article.content_en == "Translated text"
    assert "ಕನ್ನಡ" in saved_article.raw_title
    assert stats.get("translated", 0) == 1


@patch("app.services.translator._translate_deepl")
@patch("app.services.translator._translate_google_free")
def test_translate_deepl_fallback_to_google_free(mock_google, mock_deepl, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "translation_provider", "deepl")
    
    # DeepL raises TranslationError (e.g. quota exceeded)
    mock_deepl.side_effect = TranslationError("DeepL quota exceeded")
    # Google Translate succeeds
    mock_google.return_value = "Google Translated text"
    
    translated, provider = translate_to_english("ಕನ್ನಡ ಲೇಖನ", source_lang="kn")
    
    assert translated == "Google Translated text"
    assert provider == "deepl_fallback_google"
    mock_deepl.assert_called_once()
    mock_google.assert_called_once()


@pytest.mark.parametrize("status_code", [400, 401, 403, 404, 456, 429])
def test_google_free_fast_fails_without_sleep_on_int_http_status(status_code, monkeypatch):
    from app.config import settings
    from app.services.translator import clear_translator_cooldowns

    clear_translator_cooldowns()
    monkeypatch.setattr(settings, "translation_provider", "google_free")

    req = httpx.Request("POST", "https://translate.googleapis.com/translate_a/single")
    resp = httpx.Response(status_code, request=req)
    http_err = httpx.HTTPStatusError(f"HTTP {status_code}", request=req, response=resp)

    resp_mock = MagicMock()
    resp_mock.raise_for_status.side_effect = http_err

    sleep_calls = []
    monkeypatch.setattr("time.sleep", lambda s: sleep_calls.append(s))

    with patch("httpx.post", return_value=resp_mock) as mock_post:
        with pytest.raises(TranslationError):
            translate_to_english("ಕನ್ನಡ ಲೇಖನ", source_lang="kn")

    assert mock_post.call_count == 1
    assert sleep_calls == []
    clear_translator_cooldowns()


def test_deepl_403_opens_cooldown_and_falls_back_to_google_free(monkeypatch):
    from app.config import settings
    from app.services.translator import clear_translator_cooldowns, get_translator_health

    clear_translator_cooldowns()
    monkeypatch.setattr(settings, "translation_provider", "deepl")
    monkeypatch.setattr(settings, "deepl_api_key", "bad-key:fx")

    req_deepl = httpx.Request("POST", "https://api-free.deepl.com/v2/translate")
    resp_deepl = httpx.Response(403, request=req_deepl)
    deepl_err = httpx.HTTPStatusError("403 Forbidden", request=req_deepl, response=resp_deepl)

    deepl_mock = MagicMock()
    deepl_mock.raise_for_status.side_effect = deepl_err

    google_mock = MagicMock()
    google_mock.raise_for_status.return_value = None
    google_mock.json.return_value = [[["Google OK", "src", None, None, 3]]]

    calls = {"deepl": 0, "google": 0}

    def fake_post(url, **kwargs):
        if "deepl.com" in url:
            calls["deepl"] += 1
            return deepl_mock
        calls["google"] += 1
        return google_mock

    monkeypatch.setattr("time.sleep", lambda s: (_ for _ in ()).throw(AssertionError("must not sleep")))

    with patch("httpx.post", side_effect=fake_post):
        text1, prov1 = translate_to_english("ಕನ್ನಡ ಸುದ್ದಿ", source_lang="kn")
        assert text1 == "Google OK"
        assert prov1 == "deepl_fallback_google"
        assert calls["deepl"] == 1
        assert calls["google"] == 1

        health = get_translator_health()
        assert health["cooldowns"]["deepl"]["cooldown_active"] is True

        # Second call skips DeepL completely during cooldown
        text2, prov2 = translate_to_english("ಕನ್ನಡ ಸುದ್ದಿ ಎರಡು", source_lang="kn")
        assert text2 == "Google OK"
        assert prov2 == "deepl_fallback_google"
        assert calls["deepl"] == 1
        assert calls["google"] == 2

    clear_translator_cooldowns()


def test_google_429_opens_cooldown_and_skips_http_calls(monkeypatch):
    from app.config import settings
    from app.services.translator import clear_translator_cooldowns, get_translator_health

    clear_translator_cooldowns()
    monkeypatch.setattr(settings, "translation_provider", "google_free")

    req = httpx.Request("POST", "https://translate.googleapis.com/translate_a/single")
    resp = httpx.Response(429, request=req)
    err = httpx.HTTPStatusError("429 Too Many Requests", request=req, response=resp)

    resp_mock = MagicMock()
    resp_mock.raise_for_status.side_effect = err

    with patch("httpx.post", return_value=resp_mock) as mock_post:
        with pytest.raises(TranslationError):
            translate_to_english("ಕನ್ನಡ ಲೇಖನ", source_lang="kn")
        assert mock_post.call_count == 1

        health = get_translator_health()
        assert health["cooldowns"]["google_free"]["cooldown_active"] is True

        # Next call raises TranslationError immediately with 0 HTTP calls
        with pytest.raises(TranslationError):
            translate_to_english("ಕನ್ನಡ ಲೇಖನ ಎರಡು", source_lang="kn")
        assert mock_post.call_count == 1

    clear_translator_cooldowns()


def test_auto_fallback_chain_deepl_openai_groq_google(monkeypatch):
    from app.config import settings
    from app.services import translator

    translator.clear_translator_cooldowns()
    monkeypatch.setattr(settings, "translation_provider", "auto")
    monkeypatch.setattr(settings, "deepl_api_key", "deepl-key:fx")
    monkeypatch.setattr(settings, "openai_api_key", "openai-key")
    monkeypatch.setattr(settings, "groq_api_key", "groq-key")

    order = []

    def fail_deepl(chunk, lang):
        order.append("deepl")
        raise TranslationError("deepl down")

    def fail_openai(chunk, lang):
        order.append("openai")
        raise TranslationError("openai down")

    def ok_groq(chunk, lang):
        order.append("groq")
        return "Groq translation"

    def fail_if_called_google(chunk, lang):
        order.append("google_free")
        return "Google translation"

    monkeypatch.setattr(translator, "_translate_deepl", fail_deepl)
    monkeypatch.setattr(translator, "_translate_openai", fail_openai)
    monkeypatch.setattr(translator, "_translate_groq", ok_groq)
    monkeypatch.setattr(translator, "_translate_google_free", fail_if_called_google)

    text, used = translator.translate_to_english("ಕನ್ನಡ ಲೇಖನ", source_lang="kn")
    assert text == "Groq translation"
    assert used == "groq"
    assert order == ["deepl", "openai", "groq"]

    # When groq also fails, falls through to google_free
    order.clear()

    def fail_groq(chunk, lang):
        order.append("groq")
        raise TranslationError("groq down")

    monkeypatch.setattr(translator, "_translate_groq", fail_groq)
    text2, used2 = translator.translate_to_english("ಕನ್ನಡ ಲೇಖನ", source_lang="kn")
    assert text2 == "Google translation"
    assert used2 == "google_free"
    assert order == ["deepl", "openai", "groq", "google_free"]

    translator.clear_translator_cooldowns()
