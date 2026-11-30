import pytest

from app.config import Settings
from app.security import github_user


class _Response:
    def raise_for_status(self):
        pass

    def json(self):
        return {"account": {"id": 8, "login": "test-org", "type": "Organization"}}


class _AppClient:
    def __init__(self, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def get(self, *args, **kwargs):
        return _Response()


def test_installation_requires_visible_installation_and_org_admin(monkeypatch) -> None:
    class UserClient:
        installations = [{"id": 42}]
        role = "admin"

        def __init__(self, token, settings):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def paginate(self, path):
            return iter(self.installations)

        def get(self, path):
            return {"state": "active", "role": self.role}

    monkeypatch.setattr(github_user.httpx, "Client", _AppClient)
    monkeypatch.setattr(github_user, "GitHubClient", UserClient)
    monkeypatch.setattr(github_user, "create_app_jwt", lambda settings: "jwt")
    settings = Settings(_env_file=None)
    assert github_user.verify_installation_owner(settings, 42, "user-token") == "test-org"

    UserClient.role = "member"
    with pytest.raises(github_user.GitHubUserAuthorizationError, match="administrator"):
        github_user.verify_installation_owner(settings, 42, "user-token")

    UserClient.installations = []
    with pytest.raises(github_user.GitHubUserAuthorizationError, match="cannot access"):
        github_user.verify_installation_owner(settings, 42, "user-token")
