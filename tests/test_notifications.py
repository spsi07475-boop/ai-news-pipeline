import hashlib

import pytest

from app.routers import notification


@pytest.fixture(autouse=True)
def clear_registration_rate_limit():
    notification._registration_attempts.clear()
    yield
    notification._registration_attempts.clear()


def test_notification_registration_hashes_document_id(client, db):
    token = "valid_FCM-token:1234567890"

    response = client.post("/api/v1/notifications/register", json={"token": token})

    assert response.status_code == 200
    token_id = hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert db._data["device_tokens"][token_id]["token"] == token
    assert token not in db._data["device_tokens"]


@pytest.mark.parametrize("token", ["short", "invalid token with spaces", "bad/token/value"])
def test_notification_registration_rejects_invalid_tokens(client, token):
    response = client.post("/api/v1/notifications/register", json={"token": token})
    assert response.status_code == 422


def test_notification_registration_is_rate_limited(client):
    for index in range(5):
        response = client.post(
            "/api/v1/notifications/register",
            json={"token": f"valid_FCM-token:{index:02d}1234567890"},
        )
        assert response.status_code == 200

    blocked = client.post(
        "/api/v1/notifications/register",
        json={"token": "valid_FCM-token:blocked1234567890"},
    )
    assert blocked.status_code == 429


def test_notification_registration_hides_database_errors(client, db, monkeypatch):
    def broken_collection(_name):
        raise RuntimeError("private database detail")

    monkeypatch.setattr(db, "collection", broken_collection)
    response = client.post(
        "/api/v1/notifications/register",
        json={"token": "valid_FCM-token:error1234567890"},
    )

    assert response.status_code == 500
    assert response.json()["detail"] == "Unable to register notifications right now."
    assert "private database detail" not in response.text
