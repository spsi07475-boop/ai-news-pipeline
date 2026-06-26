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
