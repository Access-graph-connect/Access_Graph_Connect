import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db.models import GitHubInstallationAssignment, ProviderConnection
from app.db.session import session_scope
from app.main import app


def test_github_installation_binds_user_authorization_and_queues_sync(monkeypatch, authenticate) -> None:
    client = TestClient(app)
    tenant_id = uuid.uuid4()
    headers = authenticate(client, tenant_id)
    for key, value in {
        "GITHUB_APP_ID": "7", "GITHUB_APP_SLUG": "my-app",
        "GITHUB_APP_PRIVATE_KEY": "test-key", "GITHUB_CLIENT_ID": "client",
        "GITHUB_CLIENT_SECRET": "secret", "GITHUB_USER_REDIRECT_URI": "https://example.test/connections/github/user-callback",
        "TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    queued = []
    monkeypatch.setattr("app.api.routes.github.exchange_user_code", lambda *args: "test-user-token")
    monkeypatch.setattr("app.api.routes.github.verify_installation_owner", lambda *args: "test-org")
    monkeypatch.setattr(
        "app.api.routes.github.exchange_installation_token",
        lambda *args: {
            "token": "test-installation-token",
            "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            "permissions": {"metadata": "read"},
        },
    )
    monkeypatch.setattr(
        "app.sync.dispatch.run_connection_sync.delay",
        lambda connection_id, trigger: queued.append((connection_id, trigger)),
    )
    installation_id = int(str(uuid.uuid4().int)[:12])
    try:
        start = client.post("/connections/github/start", headers=headers)
        assert start.status_code == 200
        setup = client.get(
            "/connections/github/callback",
            params={"state": start.json()["state"], "installation_id": installation_id},
            follow_redirects=False,
        )
        assert setup.status_code == 303
        query = parse_qs(urlparse(setup.headers["location"]).query)
        assert query["code_challenge_method"] == ["S256"]
        callback = client.get(
            "/connections/github/user-callback",
            params={"state": query["state"][0], "code": "test-code"},
        )
        assert callback.status_code == 200
        assert queued == [(callback.json()["id"], "schedule")]
        assert client.get(
            "/connections/github/user-callback",
            params={"state": query["state"][0], "code": "test-code"},
        ).status_code == 400
        with session_scope() as db:
            assignment = db.get(GitHubInstallationAssignment, str(installation_id))
            connection = db.get(ProviderConnection, uuid.UUID(callback.json()["id"]))
            assert assignment.tenant_id == tenant_id
            assert connection.settings["org"] == "test-org"
            assert connection.credential_ref
    finally:
        get_settings.cache_clear()
