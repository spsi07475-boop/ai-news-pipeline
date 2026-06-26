from datetime import datetime, timezone

from app.services import backup


def test_build_firestore_backup_payload_includes_news_and_metadata(db, monkeypatch):
    monkeypatch.setattr(backup, "get_firestore_client", lambda: db)

    db.collection("news_articles").document("article-1").set({
        "title_en": "Backup headline",
        "status": "published",
        "created_at": datetime.now(timezone.utc),
    })
    db.collection("news_sources").document("source-1").set({
        "name": "Backup Source",
        "feed_url": "https://example.com/feed.xml",
    })

    payload = backup.build_firestore_backup_payload()

    assert payload["_metadata"]["source"] == "News Automation API"
    assert "news_articles" in payload["_metadata"]["collections"]
    assert payload["news_articles"][0]["id"] == "article-1"
    assert payload["news_articles"][0]["title_en"] == "Backup headline"
    assert payload["news_sources"][0]["id"] == "source-1"


def test_backup_firestore_to_github_uploads_to_configured_repo(db, monkeypatch):
    monkeypatch.setattr(backup, "get_firestore_client", lambda: db)
    monkeypatch.setattr(backup.settings, "github_backup_repo", "spsi07475-boop/news-pipeline-backups")
    monkeypatch.setattr(backup.settings, "github_backup_token", "test-token")
    monkeypatch.setattr(backup.settings, "github_backup_branch", "main")

    db.collection("news_articles").document("article-1").set({
        "title_en": "GitHub backup headline",
        "status": "published",
    })

    calls = {}

    class FakeResponse:
        status_code = 201
        text = ""

        def json(self):
            return {
                "content": {
                    "html_url": "https://github.com/spsi07475-boop/news-pipeline-backups/blob/main/backups/file.json"
                }
            }

        def raise_for_status(self):
            raise AssertionError("raise_for_status should not be called for 201")

    def fake_put(url, headers, json, timeout):
        calls["url"] = url
        calls["headers"] = headers
        calls["json"] = json
        calls["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(backup.httpx, "put", fake_put)

    url = backup.backup_firestore_to_github()

    assert url.endswith("/backups/file.json")
    assert calls["url"].startswith(
        "https://api.github.com/repos/spsi07475-boop/news-pipeline-backups/contents/backups/firestore_backup_"
    )
    assert calls["headers"]["Authorization"] == "Bearer test-token"
    assert calls["json"]["branch"] == "main"
    assert calls["json"]["content"]
