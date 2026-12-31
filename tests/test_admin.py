import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.database import get_db
from app.models import PipelineRun, RunStatus
from app.security import settings as security_settings

def test_admin_dashboard_empty(client):
    response = client.get("/api/v1/admin/dashboard")
    assert response.status_code == 200
    data = response.json()
    assert "metrics" in data
    assert data["metrics"]["total_runs"] == 0
    assert data["metrics"]["success_rate_percentage"] == 0.0
    assert data["metrics"]["avg_execution_time_ms"] == 0.0

def test_admin_dashboard_with_runs(client, db):
    db.add(PipelineRun(status=RunStatus.SUCCESS, execution_time_ms=100.0))
    db.add(PipelineRun(status=RunStatus.FAILED, execution_time_ms=50.0))
    db.add(PipelineRun(status=RunStatus.PARTIAL, execution_time_ms=150.0))
    db.commit()

    response = client.get("/api/v1/admin/dashboard")
    assert response.status_code == 200
    data = response.json()["metrics"]
    
    assert data["total_runs"] == 3
    assert data["successful_runs"] == 1
    assert data["failed_runs"] == 1
    assert data["partial_runs"] == 1
    assert data["success_rate_percentage"] == pytest.approx(66.67, 0.1)
    assert data["avg_execution_time_ms"] == 100.0

def test_admin_runs(client):
    response = client.get("/api/v1/admin/runs")
    assert response.status_code == 200
    assert isinstance(response.json(), list)

def test_admin_sources(client):
    response = client.get("/api/v1/admin/sources")
    assert response.status_code == 200
    assert "sources" in response.json()

def test_admin_scheduler_status(client):
    response = client.get("/api/v1/admin/scheduler/status")
    assert response.status_code == 200
    data = response.json()
    assert "running" in data
    assert "jobs" in data

def test_admin_public_when_auth_not_required(client, monkeypatch):
    monkeypatch.setattr(security_settings, "admin_auth_required", False)
    monkeypatch.setattr(security_settings, "api_key", "secret-admin-key")

    response = client.get("/api/v1/admin/dashboard")
    assert response.status_code == 200


def test_production_admin_is_protected_even_if_legacy_flag_is_false(client, monkeypatch):
    monkeypatch.setattr(security_settings, "admin_auth_required", False)
    monkeypatch.setattr(security_settings, "app_env", "production")
    monkeypatch.setattr(security_settings, "api_key", "server-side-key")

    response = client.get("/api/v1/admin/dashboard")
    assert response.status_code == 401

def test_admin_requires_api_key_when_configured(client, monkeypatch):
    monkeypatch.setattr(security_settings, "admin_auth_required", True)
    monkeypatch.setattr(security_settings, "api_key", "secret-admin-key")

    response = client.get("/api/v1/admin/dashboard")
    assert response.status_code == 401

def test_admin_accepts_x_api_key(client, monkeypatch):
    monkeypatch.setattr(security_settings, "admin_auth_required", True)
    monkeypatch.setattr(security_settings, "api_key", "secret-admin-key")

    response = client.get(
        "/api/v1/admin/dashboard",
        headers={"X-API-Key": "secret-admin-key"},
    )
    assert response.status_code == 200

def test_admin_accepts_bearer_api_key(client, monkeypatch):
    monkeypatch.setattr(security_settings, "admin_auth_required", True)
    monkeypatch.setattr(security_settings, "api_key", "secret-admin-key")

    response = client.get(
        "/api/v1/admin/dashboard",
        headers={"Authorization": "Bearer secret-admin-key"},
    )
    assert response.status_code == 200


def test_admin_login_returns_session_token(client, monkeypatch):
    monkeypatch.setattr(security_settings, "admin_auth_required", True)
    monkeypatch.setattr(security_settings, "api_key", "server-side-key")
    monkeypatch.setattr(security_settings, "admin_username", "manager")
    monkeypatch.setattr(security_settings, "admin_password", "strong-password")
    monkeypatch.setattr(security_settings, "admin_session_secret", "session-secret")

    login = client.post(
        "/api/v1/admin/auth/login",
        json={"username": "manager", "password": "strong-password"},
    )

    assert login.status_code == 200
    token = login.json()["access_token"]
    assert token

    response = client.get(
        "/api/v1/admin/dashboard",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200


def test_admin_login_rejects_wrong_password(client, monkeypatch):
    monkeypatch.setattr(security_settings, "admin_username", "manager")
    monkeypatch.setattr(security_settings, "admin_password", "strong-password")
    monkeypatch.setattr(security_settings, "admin_session_secret", "session-secret")

    response = client.post(
        "/api/v1/admin/auth/login",
        json={"username": "manager", "password": "wrong-password"},
    )

    assert response.status_code == 401


def test_default_demo_login_and_user_management(client, monkeypatch):
    monkeypatch.setattr(security_settings, "admin_auth_required", True)
    monkeypatch.setattr(security_settings, "admin_username", "demo")
    monkeypatch.setattr(security_settings, "admin_password", "demo123")
    monkeypatch.setattr(security_settings, "admin_session_secret", "test-session-secret")

    login = client.post("/api/v1/admin/auth/login", json={"username": "demo", "password": "demo123"})
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    created = client.post("/api/v1/admin/users", headers=headers, json={
        "username": "reader1", "name": "Reader One", "email": "reader@example.com",
        "password": "reader123", "is_active": True,
    })
    assert created.status_code == 201
    user_id = created.json()["id"]
    assert client.get("/api/v1/admin/users", headers=headers).json()["total"] == 1
    updated = client.put(f"/api/v1/admin/users/{user_id}", headers=headers, json={
        "username": "reader1", "name": "Updated Reader", "email": "updated@example.com",
        "is_active": False,
    })
    assert updated.status_code == 200
    assert updated.json()["name"] == "Updated Reader"
    assert updated.json()["is_active"] is False
    assert client.delete(f"/api/v1/admin/users/{user_id}", headers=headers).status_code == 204


def test_admin_can_change_password(client, monkeypatch):
    monkeypatch.setattr(security_settings, "admin_auth_required", True)
    monkeypatch.setattr(security_settings, "admin_username", "demo")
    monkeypatch.setattr(security_settings, "admin_password", "demo123")
    monkeypatch.setattr(security_settings, "admin_session_secret", "test-session-secret")
    login = client.post("/api/v1/admin/auth/login", json={"username": "demo", "password": "demo123"})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    changed = client.post("/api/v1/admin/auth/change-password", headers=headers, json={
        "current_password": "demo123", "new_password": "new-demo-123",
    })
    assert changed.status_code == 200
    assert client.post("/api/v1/admin/auth/login", json={"username": "demo", "password": "demo123"}).status_code == 401
    assert client.post("/api/v1/admin/auth/login", json={"username": "demo", "password": "new-demo-123"}).status_code == 200


def test_secondary_admin_can_delete_demo_primary_admin(client, monkeypatch):
    monkeypatch.setattr(security_settings, "admin_auth_required", True)
    monkeypatch.setattr(security_settings, "admin_username", "demo")
    monkeypatch.setattr(security_settings, "admin_password", "demo123")
    monkeypatch.setattr(security_settings, "admin_session_secret", "test-session-secret")

    demo_login = client.post("/api/v1/admin/auth/login", json={"username": "demo", "password": "demo123"})
    assert demo_login.status_code == 200
    demo_headers = {"Authorization": f"Bearer {demo_login.json()['access_token']}"}

    # Demo cannot delete itself.
    assert client.delete("/api/v1/admin/users/primary", headers=demo_headers).status_code == 400

    # Create a second full admin.
    created = client.post("/api/v1/admin/users", headers=demo_headers, json={
        "username": "owner2",
        "name": "Owner Two",
        "email": "owner2@example.com",
        "password": "StrongPassword!1",
        "role": "admin",
        "is_active": True,
    })
    assert created.status_code == 201
    owner2_id = created.json()["id"]

    # Second admin logs in, sees primary demo account, and deletes it.
    owner2_login = client.post("/api/v1/admin/auth/login", json={"username": "owner2", "password": "StrongPassword!1"})
    assert owner2_login.status_code == 200
    owner2_headers = {"Authorization": f"Bearer {owner2_login.json()['access_token']}"}

    listing = client.get("/api/v1/admin/users", headers=owner2_headers).json()
    assert listing["primary"]["id"] == "primary"
    assert listing["primary"]["username"] == "demo"

    # Secondary admin cannot edit primary password via PUT.
    assert client.put("/api/v1/admin/users/primary", headers=owner2_headers, json={
        "username": "demo", "name": "Demo", "email": "d@example.com", "is_active": True,
    }).status_code == 400

    # Deleting primary permanently disables demo login and invalidates its existing token.
    assert client.delete("/api/v1/admin/users/primary", headers=owner2_headers).status_code == 204
    assert client.get("/api/v1/admin/auth/me", headers=demo_headers).status_code == 401
    assert client.post("/api/v1/admin/auth/login", json={"username": "demo", "password": "demo123"}).status_code == 401

    # Primary no longer appears in listing.
    assert client.get("/api/v1/admin/users", headers=owner2_headers).json()["primary"] is None

    # Secondary admin still retains full admin access (e.g., audit logs) and cannot remove the last admin.
    assert client.get("/api/v1/admin/audit-logs", headers=owner2_headers).status_code == 200
    assert client.put(f"/api/v1/admin/users/{owner2_id}", headers=owner2_headers, json={
        "username": "owner2", "name": "Owner Two", "email": "owner2@example.com",
        "role": "editor", "is_active": True,
    }).status_code == 400


@pytest.mark.parametrize("path", ["/live", "/health", "/"])
def test_head_health_live_and_root_return_200(client, path):
    get_resp = client.get(path)
    head_resp = client.head(path)
    assert get_resp.status_code == 200
    assert head_resp.status_code == 200


def test_admin_articles_does_not_trigger_backup_scans(client, db, monkeypatch):
    from datetime import datetime, timezone
    import app.routers.admin as admin_router
    import app.services.backup as backup_service

    assert not hasattr(admin_router, "_maybe_trigger_backup")

    now = datetime.now(timezone.utc)
    for i in range(505):
        db.collection("news_articles").document(f"art-{i}").set({
            "source_id": "src-1",
            "raw_title": f"Article {i}",
            "title_en": f"Article {i}",
            "status": "published",
            "category": "General",
            "created_at": now,
            "published_at": now,
        })

    backup_calls = []
    monkeypatch.setattr(backup_service, "backup_firestore_to_github", lambda *a, **kw: backup_calls.append(True))

    observed_limits = []
    orig_collection = db.collection

    def tracked_collection(name):
        col = orig_collection(name)
        if name == "news_articles":
            orig_order_by = col.order_by
            orig_where = col.where

            def wrap_query(q):
                orig_limit = q.limit

                def tracked_limit(n):
                    observed_limits.append(n)
                    return orig_limit(n)

                q.limit = tracked_limit
                return q

            def tracked_order_by(*args, **kwargs):
                return wrap_query(orig_order_by(*args, **kwargs))

            def tracked_where(*args, **kwargs):
                return wrap_query(orig_where(*args, **kwargs))

            col.order_by = tracked_order_by
            col.where = tracked_where
        return col

    monkeypatch.setattr(db, "collection", tracked_collection)

    resp = client.get("/api/v1/admin/articles?page=1&page_size=40")
    assert resp.status_code == 200
    assert backup_calls == []
    assert observed_limits == [120]

    observed_limits.clear()
    resp_filtered = client.get("/api/v1/admin/articles?page=1&page_size=40&status=published")
    assert resp_filtered.status_code == 200
    assert observed_limits == [250]

    observed_limits.clear()
    resp_capped = client.get("/api/v1/admin/articles?page=20&page_size=100&status=published")
    assert resp_capped.status_code == 200
    assert observed_limits == [400]


def test_admin_dashboard_and_audit_logs_use_bounded_limits(client, db, monkeypatch):
    observed_limits = {}
    orig_collection = db.collection

    def tracked_collection(name):
        col = orig_collection(name)
        if name in ("pipeline_runs", "admin_audit_logs"):
            orig_order_by = col.order_by

            def tracked_order_by(*args, **kwargs):
                q = orig_order_by(*args, **kwargs)
                orig_limit = q.limit

                def tracked_limit(n):
                    observed_limits[name] = n
                    return orig_limit(n)

                q.limit = tracked_limit
                return q

            col.order_by = tracked_order_by
        return col

    monkeypatch.setattr(db, "collection", tracked_collection)

    assert client.get("/api/v1/admin/dashboard").status_code == 200
    assert observed_limits.get("pipeline_runs") == 50

    assert client.get("/api/v1/admin/audit-logs").status_code == 200
    assert observed_limits.get("admin_audit_logs") == 100


def test_public_snapshot_reuses_news_sources_cache(client, db, monkeypatch):
    from datetime import datetime, timezone
    from app.routers import news as news_router
    from app.services.public_cache import clear_public_news_cache

    now = datetime.now(timezone.utc)
    db.collection("news_sources").document("src-1").set({
        "name": "Test Source",
        "domain": "test.example.com",
        "feed_url": "https://test.example.com/rss",
        "is_active": True,
    })
    db.collection("news_articles").document("art-1").set({
        "source_id": "src-1",
        "url_hash": "hash-1",
        "original_url": "https://test.example.com/1",
        "raw_title": "Cached Source Story",
        "title_en": "Cached Source Story",
        "summary": "Summary",
        "category": "General",
        "status": "published",
        "slug": "cached-source-story",
        "published_at": now,
    })

    source_reads = 0
    orig_collection = db.collection

    def tracked_collection(name):
        nonlocal source_reads
        if name == "news_sources":
            source_reads += 1
        return orig_collection(name)

    monkeypatch.setattr(db, "collection", tracked_collection)

    assert client.get("/api/v1/news/").status_code == 200
    assert source_reads == 1

    # _get_sources_map reuses cached sources without extra news_sources read
    sources = news_router._get_sources_map(db)
    assert "src-1" in sources
    assert source_reads == 1

    # Clearing public cache invalidates both snapshot and sources cache
    clear_public_news_cache()
    assert client.get("/api/v1/news/").status_code == 200
    assert source_reads == 2

