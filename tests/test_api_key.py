from django.test import override_settings


@override_settings(API_KEY="secret-key")
def test_requires_api_key_for_protected_paths(client, db):
    assert client.get("/health").status_code == 200
    assert client.get("/other").status_code == 401


@override_settings(API_KEY="secret-key")
def test_accepts_valid_api_key(client):
    response = client.get("/other", headers={"X-API-Key": "secret-key"})
    assert response.status_code == 404


@override_settings(API_KEY="secret-key")
def test_rejects_invalid_api_key(client):
    response = client.get("/other", headers={"X-API-Key": "wrong"})
    assert response.status_code == 401


def test_auth_disabled_without_api_key(client):
    assert client.get("/other").status_code == 404
