"""Verify that the authorizing GitHub user administers an installation."""

import httpx

from app.config import Settings
from app.connectors.github import GitHubClient
from app.security.github_app import create_app_jwt


class GitHubUserAuthorizationError(RuntimeError):
    pass


def exchange_user_code(settings: Settings, code: str, verifier: str) -> str:
    with httpx.Client(timeout=30.0) as client:
        response = client.post(
            settings.github_web_base.rstrip("/") + "/login/oauth/access_token",
            headers={"Accept": "application/json"},
            data={
                "client_id": settings.github_client_id,
                "client_secret": settings.github_client_secret,
                "code": code,
                "redirect_uri": settings.github_user_redirect_uri,
                "code_verifier": verifier,
            },
        )
        response.raise_for_status()
        payload = response.json()
    token = payload.get("access_token") if isinstance(payload, dict) else None
    if not isinstance(token, str) or not token:
        raise GitHubUserAuthorizationError("GitHub user authorization was not granted")
    return token


def verify_installation_owner(settings: Settings, installation_id: int, user_token: str) -> str:
    with httpx.Client(base_url=settings.github_api_base, timeout=30.0) as app_client:
        response = app_client.get(
            f"/app/installations/{installation_id}",
            headers={
                "Authorization": f"Bearer {create_app_jwt(settings)}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        response.raise_for_status()
        installation = response.json()
    if not isinstance(installation, dict):
        raise GitHubUserAuthorizationError("GitHub installation response is invalid")
    account = installation.get("account")
    if not isinstance(account, dict) or not isinstance(account.get("login"), str):
        raise GitHubUserAuthorizationError("GitHub installation account is unavailable")
    with GitHubClient(user_token, settings=settings) as client:
        installations = client.paginate("/user/installations")
        if not any(item.get("id") == installation_id for item in installations):
            raise GitHubUserAuthorizationError("GitHub user cannot access this installation")
        if account.get("type") == "Organization":
            membership = client.get(f"/user/memberships/orgs/{account['login']}")
            if not isinstance(membership, dict) or (
                membership.get("state") != "active" or membership.get("role") != "admin"
            ):
                raise GitHubUserAuthorizationError("GitHub organization administrator required")
        elif account.get("type") == "User":
            user = client.get("/user")
            if not isinstance(user, dict) or user.get("id") != account.get("id"):
                raise GitHubUserAuthorizationError("GitHub account owner required")
        else:
            raise GitHubUserAuthorizationError("unsupported GitHub installation account type")
    return account["login"]
