from datetime import datetime, timezone

from app.services import backup
from app.services import maintenance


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


def test_archive_articles_uploads_to_dedicated_github_folder(monkeypatch):
    monkeypatch.setattr(backup.settings, "github_backup_repo", "owner/archive")
    monkeypatch.setattr(backup.settings, "github_backup_token", "token")
    calls = {}

    class FakeResponse:
        status_code = 201
        def json(self):
            return {"content": {"html_url": "https://github.com/owner/archive/file.json"}}

    def fake_put(url, **kwargs):
        calls["url"] = url
        return FakeResponse()

    class MissingResponse:
        status_code = 404

    monkeypatch.setattr(backup.httpx, "get", lambda *args, **kwargs: MissingResponse())
    monkeypatch.setattr(backup.httpx, "put", fake_put)
    result = backup.archive_articles_to_github(
        [{"id": "old-1", "title_en": "Older story"}],
        cutoff=datetime(2026, 6, 26, tzinfo=timezone.utc),
    )

    assert result.endswith("file.json")
    assert "/contents/archives/news_unknown-date.json" in calls["url"]


def test_archive_rerun_deduplicates_existing_article_ids(monkeypatch):
    monkeypatch.setattr(backup.settings, "github_backup_repo", "owner/archive")
    monkeypatch.setattr(backup.settings, "github_backup_token", "token")
    existing = {
        "_metadata": {"article_count": 1},
        "news_articles": [{"id": "old-1", "title_en": "Existing"}],
    }

    class ExistingResponse:
        status_code = 200
        def json(self):
            return {
                "sha": "existing-sha",
                "html_url": "https://github.com/owner/archive/news_2026-06.json",
                "content": backup.base64.b64encode(backup.json.dumps(existing).encode()).decode(),
            }

    monkeypatch.setattr(backup.httpx, "get", lambda *args, **kwargs: ExistingResponse())
    monkeypatch.setattr(
        backup.httpx,
        "put",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("unchanged archive must not be uploaded again")),
    )

    result = backup.archive_articles_to_github(
        [{"id": "old-1", "title_en": "Existing", "published_at": "2026-06-24T00:00:00+00:00"}],
        cutoff=datetime(2026, 6, 26, tzinfo=timezone.utc),
    )

    assert result.endswith("news_2026-06.json")


def test_old_published_news_is_deleted_only_after_archive_succeeds(db, monkeypatch):
    now = datetime(2026, 6, 28, 8, tzinfo=timezone.utc)
    db.collection("news_articles").document("old").set({
        "status": "published",
        "title_en": "Old",
        "created_at": datetime(2026, 6, 24, tzinfo=timezone.utc),
        "published_at": datetime(2026, 6, 24, tzinfo=timezone.utc),
    })
    db.collection("news_articles").document("current").set({
        "status": "published",
        "title_en": "Current",
        "created_at": now,
        "published_at": now,
    })
    monkeypatch.setattr(
        maintenance,
        "archive_articles_to_github",
        lambda articles, cutoff: "https://github.com/owner/archive/old.json",
    )

    result = maintenance.archive_old_published_articles(db, now=now)

    assert result["deleted"] == 1
    assert not db.collection("news_articles").document("old").get().exists
    assert db.collection("news_articles").document("current").get().exists


def test_archive_failure_preserves_old_published_news(db, monkeypatch):
    now = datetime(2026, 6, 28, 8, tzinfo=timezone.utc)
    db.collection("news_articles").document("old").set({
        "status": "published",
        "created_at": datetime(2026, 6, 24, tzinfo=timezone.utc),
        "published_at": datetime(2026, 6, 24, tzinfo=timezone.utc),
    })

    def fail_archive(*args, **kwargs):
        raise RuntimeError("GitHub unavailable")

    monkeypatch.setattr(maintenance, "archive_articles_to_github", fail_archive)
    try:
        maintenance.archive_old_published_articles(db, now=now)
        assert False, "archive failure should propagate"
    except RuntimeError:
        pass

    assert db.collection("news_articles").document("old").get().exists
