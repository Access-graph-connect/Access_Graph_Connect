"""GitHub installation and user authorization flow."""

import base64
import hashlib
import secrets
import uuid
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse, Response
from jwt.exceptions import PyJWTError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_tenant_id, get_user_session
from app.api.schemas import ConnectionOut, GitHubStartOut
from app.config import get_settings
from app.connectors.errors import ConnectorError
from app.db.models import GitHubInstallationAssignment, ProviderConnection, Tenant, UserAccount, UserSession
from app.enums import ConnectionStatus, Provider
from app.security.credentials import CredentialError, replace_connection_token
from app.security.github_app import exchange_installation_token, parse_token_expiry
from app.security.github_user import (
    GitHubUserAuthorizationError, exchange_user_code, verify_installation_owner,
)
from app.security.oauth_attempts import consume_attempt, create_attempt
from app.sync.dispatch import SyncQueueError, commit_and_publish_initial

router = APIRouter(tags=["github"])


@router.post("/connections/github/start", response_model=GitHubStartOut)
def start_github_installation(
    tenant_id: uuid.UUID = Depends(get_tenant_id),
    session: UserSession = Depends(get_user_session),
    db: Session = Depends(get_db),
) -> GitHubStartOut:
    if db.get(Tenant, tenant_id).is_demo:
        raise HTTPException(status_code=403, detail="live integrations are disabled for the demo")
    settings = get_settings()
    redirect = urlsplit(settings.github_user_redirect_uri)
    if (
        not settings.github_app_slug or not settings.github_app_id
        or not settings.github_app_private_key or not settings.github_client_id
        or not settings.github_client_secret or not settings.token_encryption_key
        or not redirect.hostname
        or not (redirect.scheme == "https" or (
            redirect.scheme == "http" and redirect.hostname in {"localhost", "127.0.0.1", "::1"}
        ))
        or redirect.username or redirect.password
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="GitHub App installation and user OAuth credentials are not fully configured",
        )
    state = create_attempt(db, session, tenant_id, "github")
    query = urlencode({"state": state})
    return GitHubStartOut(
        install_url=(
            f"{settings.github_web_base}/apps/{settings.github_app_slug}"
            f"/installations/new?{query}"
        ),
        state=state,
    )


@router.get("/connections/github/callback")
def github_callback(
    state: str = Query(...),
    installation_id: int = Query(..., gt=0),
    setup_action: str = Query(default="install"),
    db: Session = Depends(get_db),
    session: UserSession = Depends(get_user_session),
) -> RedirectResponse:
    tenant_id = consume_attempt(db, session, state, "github").tenant_id
    assignment = db.get(GitHubInstallationAssignment, str(installation_id))
    if assignment is not None and assignment.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="GitHub installation belongs to another organization",
        )
    settings = get_settings()
    if not settings.github_client_id or not settings.github_client_secret or not settings.github_user_redirect_uri:
        raise HTTPException(status_code=503, detail="GitHub user authorization is not configured")
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).decode().rstrip("=")
    user_state = create_attempt(
        db, session, tenant_id, "github-user",
        installation_id=str(installation_id), pkce_verifier=verifier,
    )
    db.commit()
    query = urlencode({
        "client_id": settings.github_client_id,
        "redirect_uri": settings.github_user_redirect_uri,
        "state": user_state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    return RedirectResponse(f"{settings.github_web_base}/login/oauth/authorize?{query}", status_code=303)


@router.get("/connections/github/user-callback", response_model=ConnectionOut)
def github_user_callback(
    request: Request,
    state: str = Query(...),
    code: str | None = Query(default=None, max_length=500),
    error: str | None = Query(default=None),
    db: Session = Depends(get_db),
    session: UserSession = Depends(get_user_session),
) -> ProviderConnection | Response:
    attempt = consume_attempt(db, session, state, "github-user")
    if error or not code or not attempt.installation_id or not attempt.pkce_verifier:
        raise HTTPException(status_code=400, detail="GitHub user authorization was not completed")
    tenant_id = attempt.tenant_id
    installation_id = int(attempt.installation_id)
    settings = get_settings()
    try:
        user_token = exchange_user_code(settings, code, attempt.pkce_verifier)
        account_name = verify_installation_owner(settings, installation_id, user_token)
    except GitHubUserAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (httpx.HTTPError, ConnectorError, PyJWTError, ValueError) as exc:
        raise HTTPException(
            status_code=502, detail="GitHub user authorization could not be verified"
        ) from exc
    assignment = db.get(GitHubInstallationAssignment, str(installation_id))
    if assignment is not None and assignment.tenant_id != tenant_id:
        raise HTTPException(status_code=403, detail="GitHub installation belongs to another organization")
    if assignment is None:
        db.add(GitHubInstallationAssignment(
            installation_id=str(installation_id), tenant_id=tenant_id
        ))
        try:
            db.flush()
        except IntegrityError as exc:
            raise HTTPException(status_code=409, detail="GitHub installation is already assigned") from exc
    try:
        token_response = exchange_installation_token(settings, installation_id)
    except (httpx.HTTPError, PyJWTError, ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="installation token exchange failed",
        ) from exc

    token = token_response.get("token")
    if not token:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="provider did not return an installation token",
        )
    try:
        credential_expires_at = parse_token_expiry(token_response)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="provider did not return a valid installation token expiry",
        ) from exc

    scopes = sorted((token_response.get("permissions") or {}).keys())

    connection = db.scalar(
        select(ProviderConnection).where(
            ProviderConnection.tenant_id == tenant_id,
            ProviderConnection.provider == Provider.GITHUB,
            ProviderConnection.external_workspace_id == str(installation_id),
        )
    )
    if connection is None:
        connection = ProviderConnection(
            tenant_id=tenant_id,
            provider=Provider.GITHUB,
            external_workspace_id=str(installation_id),
        )
        db.add(connection)
    connection.scopes = scopes
    connection.settings = {**(connection.settings or {}), "org": account_name}
    connection.status = ConnectionStatus.ACTIVE
    connection.credential_expires_at = credential_expires_at
    try:
        replace_connection_token(db, connection, token)
    except CredentialError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="credential encryption is not configured correctly",
        ) from exc
    db.flush()

    session.selected_tenant_id = tenant_id
    db.get(UserAccount, session.user_id).selected_tenant_id = tenant_id
    try:
        commit_and_publish_initial(db, connection)
    except SyncQueueError as exc:
        raise HTTPException(
            status_code=503,
            detail="Connection saved, but initial sync could not be queued; the scheduler will retry.",
        ) from exc
    if "text/html" in request.headers.get("accept", ""):
        return RedirectResponse("/dashboard?section=integrations", status_code=303)
    return connection
