"""GET /version build identity — #2289."""


def test_version_returns_three_keys(fastapi_client, monkeypatch):
    monkeypatch.setenv("ATLAS_BUILD_REVISION", "abc123")
    body = fastapi_client.get("/version").json()
    assert set(body) == {"revision", "plugin_lock_sha256", "code_mode"}
    assert body["revision"] == "abc123"


def test_version_needs_a_token_when_auth_is_required(fastapi_client, monkeypatch):
    monkeypatch.setenv("BACKEND_IDENTITY_AUTH", "required")
    monkeypatch.setenv("BACKEND_INTERNAL_API_TOKEN", "t")
    assert fastapi_client.get("/version").status_code == 401
    assert fastapi_client.get("/version", headers={"Authorization": "Bearer t"}).status_code == 200
