"""Slack OAuth installation flow."""

import uuid
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_tenant_id, get_user_session
from app.api.schemas import ConnectionOut, SlackStartOut
from app.config import get_settings
from app.db.models import ProviderConnection, Tenant, UserAccount, UserSession
from app.enums import ConnectionStatus, Provider
from app.security.credentials import CredentialError, replace_connection_token
from app.security.oauth_attempts import consume_attempt, create_attempt
from app.security.slack_oauth import SlackOAuthError, exchange_oauth_code
from app.sync.dispatch import SyncQueueError, commit_and_publish_initial

router = APIRouter(tags=["slack"])
_BOT_SCOPES = "users:read,channels:read,groups:read"


def _validate_redirect_uri(uri: str) -> None:
    parsed = urlsplit(uri)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Slack OAuth requires an HTTPS redirect URI",
        )


@router.post("/connections/slack/start", response_model=SlackStartOut)
def start_slack_installation(
    tenant_id: uuid.UUID = Depends(get_tenant_id),
    session: UserSession = Depends(get_user_session),
    db: Session = Depends(get_db),
) -> SlackStartOut:
    if db.get(Tenant, tenant_id).is_demo:
        raise HTTPException(status_code=403, detail="live integrations are disabled for the demo")
    settings = get_settings()
    if not settings.slack_client_id or not settings.slack_redirect_uri:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Slack app is not configured "
                "(SLACK_CLIENT_ID or SLACK_REDIRECT_URI missing)"
            ),
        )
    _validate_redirect_uri(settings.slack_redirect_uri)
    state = create_attempt(db, session, tenant_id, "slack")
    query = urlencode(
        {
            "client_id": settings.slack_client_id,
            "scope": _BOT_SCOPES,
            "redirect_uri": settings.slack_redirect_uri,
            "state": state,
        }
    )
    return SlackStartOut(
        authorize_url=f"https://slack.com/oauth/v2/authorize?{query}",
        state=state,
    )


@router.get("/connections/slack/callback", response_model=ConnectionOut)
def slack_callback(
    request: Request,
    state: str = Query(...),
    code: str | None = Query(default=None),
    error: str | None = Query(default=None),
    db: Session = Depends(get_db),
    session: UserSession = Depends(get_user_session),
) -> ProviderConnection | Response:
    tenant_id = consume_attempt(db, session, state, "slack").tenant_id
    if error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Slack installation denied"
        )
    if not code:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="missing OAuth code"
        )

    settings = get_settings()
    _validate_redirect_uri(settings.slack_redirect_uri)
    if not settings.slack_client_secret or not settings.token_encryption_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Slack OAuth requires SLACK_CLIENT_SECRET and "
                "TOKEN_ENCRYPTION_KEY to be configured"
            ),
        )
    try:
        token_response = exchange_oauth_code(settings, code)
    except (SlackOAuthError, httpx.HTTPError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Slack OAuth token exchange failed",
        ) from exc

    token = token_response.get("access_token")
    if token_response.get("refresh_token") or token_response.get("expires_in"):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Slack token rotation is not supported; configure a non-rotating bot token.",
        )
    team = token_response.get("team") or {}
    team_id = team.get("id")
    if not token or not team_id:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Slack did not return a bot token and workspace id",
        )

    connection = db.scalar(
        select(ProviderConnection).where(
            ProviderConnection.tenant_id == tenant_id,
            ProviderConnection.provider == Provider.SLACK,
            ProviderConnection.external_workspace_id == str(team_id),
        )
    )
    if connection is None:
        connection = ProviderConnection(
            tenant_id=tenant_id,
            provider=Provider.SLACK,
            external_workspace_id=str(team_id),
        )
        db.add(connection)
    connection.scopes = sorted(
        scope for scope in str(token_response.get("scope") or "").split(",") if scope
    )
    connection.settings = {
        "workspace_name": team.get("name"),
        "app_id": token_response.get("app_id"),
    }
    connection.status = ConnectionStatus.ACTIVE
    connection.credential_expires_at = None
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
