import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.main import app
from app.database import Base, get_db
from app.models import PipelineRun, RunStatus

client = TestClient(app)

_engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=_engine)


def _override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def setup_database():
    Base.metadata.create_all(bind=_engine)
    app.dependency_overrides[get_db] = _override_get_db
    yield
    Base.metadata.drop_all(bind=_engine)
    app.dependency_overrides.clear()

@pytest.fixture(autouse=True)
def clear_db():
    db = TestingSessionLocal()
    db.query(PipelineRun).delete()
    db.commit()
    db.close()

def test_admin_dashboard_empty():
    response = client.get("/api/v1/admin/dashboard")
    assert response.status_code == 200
    data = response.json()
    assert "metrics" in data
    assert data["metrics"]["total_runs"] == 0
    assert data["metrics"]["success_rate_percentage"] == 0.0
    assert data["metrics"]["avg_execution_time_ms"] == 0.0

def test_admin_dashboard_with_runs():
    db = TestingSessionLocal()
    db.add(PipelineRun(status=RunStatus.SUCCESS, execution_time_ms=100.0))
    db.add(PipelineRun(status=RunStatus.FAILED, execution_time_ms=50.0))
    db.add(PipelineRun(status=RunStatus.PARTIAL, execution_time_ms=150.0))
    db.commit()
    db.close()

    response = client.get("/api/v1/admin/dashboard")
    assert response.status_code == 200
    data = response.json()["metrics"]
    
    assert data["total_runs"] == 3
    assert data["successful_runs"] == 1
    assert data["failed_runs"] == 1
    assert data["partial_runs"] == 1
    assert data["success_rate_percentage"] == pytest.approx(66.67, 0.1)
    assert data["avg_execution_time_ms"] == 100.0

def test_admin_runs():
    response = client.get("/api/v1/admin/runs")
    assert response.status_code == 200
    assert isinstance(response.json(), list)

def test_admin_sources():
    response = client.get("/api/v1/admin/sources")
    assert response.status_code == 200
    assert "sources" in response.json()

def test_admin_scheduler_status():
    response = client.get("/api/v1/admin/scheduler/status")
    assert response.status_code == 200
    data = response.json()
    assert "running" in data
    assert "jobs" in data
