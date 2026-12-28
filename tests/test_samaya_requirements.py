from datetime import datetime, timezone
from pathlib import Path

from app.models import ArticleStatus, NewsArticle, NewsSource
from app.services.collector import DEPRECATED_FEED_URLS, seed_sources_if_empty


def _article(source_id: str, index: int, language: str = "en") -> NewsArticle:
    kannada = language == "kn"
    title = f"ಕನ್ನಡ ಸುದ್ದಿ {index}" if kannada else f"English story {index}"
    content = f"ಇದು ಮೂಲ ಕನ್ನಡ ವಿಷಯ {index}" if kannada else f"Original English content {index}"
    return NewsArticle(
        source_id=source_id,
        url_hash=f"hash-{language}-{index}",
        original_url=f"https://example.com/{language}/{index}",
        raw_title=title,
        raw_content=content,
        original_language=language,
        title_en=None if kannada else title,
        content_en=None if kannada else content,
        summary=None if kannada else f"English summary {index}",
        status=ArticleStatus.PUBLISHED.value,
        slug=f"story-{language}-{index}",
        published_at=datetime.now(timezone.utc),
    )


def test_feed_returns_40_articles_and_language_filters(client, db):
    source = NewsSource(name="Test Publisher", domain="example.com", feed_url="https://example.com/feed")
    db.add(source)
    for index in range(45):
        db.add(_article(source.id, index, "en"))
    db.add(_article(source.id, 100, "kn"))
    db.commit()

    english = client.get("/api/v1/news/?page=1&page_size=40&language=en")
    assert english.status_code == 200
    assert english.json()["total"] == 45
    assert len(english.json()["items"]) == 40
    assert all(item["language"] == "en" for item in english.json()["items"])

    kannada = client.get("/api/v1/news/?page=1&page_size=40&language=kn")
    assert kannada.status_code == 200
    item = kannada.json()["items"][0]
    assert item["language"] == "kn"
    assert item["title"] == "ಕನ್ನಡ ಸುದ್ದಿ 100"
    assert "ಇದು ಮೂಲ ಕನ್ನಡ ವಿಷಯ" in item["summary"]


def test_default_sources_are_added_without_duplicates(db):
    db.add(NewsSource(name="Existing", domain="example.com", feed_url="https://example.com/feed"))
    db.commit()
    seed_sources_if_empty(db)
    sources = [doc.to_dict() for doc in db.collection("news_sources").stream()]
    assert any(source.get("name") == "Prajavani" for source in sources)
    assert any(source.get("name") == "Suvarna News" for source in sources)
    feed_urls = [source.get("feed_url") for source in sources]
    assert len(feed_urls) == len(set(feed_urls))
    assert not any(url in DEPRECATED_FEED_URLS for url in feed_urls)
    assert not any(source.get("domain") == "suddimahiti.com" for source in sources)


def test_update_detection_files_and_references_are_removed():
    mobile = Path(__file__).parents[1] / "mobile"
    assert not (mobile / "public" / "app-version.json").exists()
    assert not (mobile / "src" / "hooks" / "useAppUpdate.js").exists()
    text = "\n".join(
        path.read_text(encoding="utf-8")
        for path in [mobile / "src" / "App.jsx", mobile / "vite.config.js", mobile / "public" / "sw.js"]
    )
    assert "app-version.json" not in text
    assert "useAppUpdate" not in text
    assert "AppUpdate" not in text
