"""Verify, deduplicate and dispatch provider webhook events."""

import hashlib
import json
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.config import get_settings
from app.db.models import GitHubInstallationAssignment, ProviderConnection, WebhookInbox
from app.enums import ConnectionStatus, Provider, SyncTrigger, WebhookStatus
from app.security.slack_webhook import verify_slack_signature
from app.security.webhook_verify import verify_github_signature
from app.sync.dispatch import SyncQueueError, publish_sync

router = APIRouter(tags=["webhooks"])


def _record_and_dispatch(
    db: Session, inbox: WebhookInbox, connection_ids: list[str]
) -> str:
    provider, delivery_id, payload_hash = inbox.provider, inbox.delivery_id, inbox.payload_hash
    db.add(inbox)
    try:
        db.flush()
        db.commit()
    except IntegrityError:
        db.rollback()

    existing = db.scalar(
        select(WebhookInbox).where(
            WebhookInbox.provider == provider,
            WebhookInbox.delivery_id == delivery_id,
        ).with_for_update()
    )
    if existing is None:
        raise HTTPException(status_code=500, detail="webhook inbox could not be recorded")
    if existing.payload_hash != payload_hash:
        raise HTTPException(status_code=409, detail="webhook delivery payload changed")
    if existing.status == WebhookStatus.PROCESSED:
        return WebhookStatus.DUPLICATE.value
    try:
        for connection_id in connection_ids:
            publish_sync(connection_id, SyncTrigger.WEBHOOK)
    except SyncQueueError as exc:
        raise HTTPException(status_code=503, detail="webhook sync could not be queued") from exc
    existing.status = WebhookStatus.PROCESSED
    existing.processed_at = datetime.now(UTC)
    db.flush()
    return WebhookStatus.RECEIVED.value


@router.post("/webhooks/github")
async def github_webhook(
    request: Request,
    x_hub_signature_256: str | None = Header(default=None),
    x_github_delivery: str | None = Header(default=None),
    x_github_event: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    body = await request.body()
    settings = get_settings()

    if not x_github_delivery or len(x_github_delivery) > 200:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="missing X-GitHub-Delivery header",
        )

    valid = verify_github_signature(
        settings.github_webhook_secret, body, x_hub_signature_256
    )
    if not valid:
        # Invalid signature never changes state.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid signature"
        )

    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="invalid JSON body") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="invalid event payload")
    installation = payload.get("installation")
    installation_id = installation.get("id") if isinstance(installation, dict) else None
    connections = []
    if isinstance(installation_id, int) and not isinstance(installation_id, bool):
        assignment = db.get(GitHubInstallationAssignment, str(installation_id))
        if assignment is not None:
            connections = db.scalars(
                select(ProviderConnection).where(
                    ProviderConnection.tenant_id == assignment.tenant_id,
                    ProviderConnection.provider == Provider.GITHUB,
                    ProviderConnection.external_workspace_id == str(installation_id),
                    ProviderConnection.status.in_((ConnectionStatus.ACTIVE, ConnectionStatus.DEGRADED)),
                )
            ).all()
    connection = connections[0] if len(connections) == 1 else None
    inbox = WebhookInbox(
        tenant_id=connection.tenant_id if connection else None,
        connection_id=connection.id if connection else None,
        provider=Provider.GITHUB,
        delivery_id=x_github_delivery,
        signature_valid=True,
        payload_hash=hashlib.sha256(body).hexdigest(),
        status=WebhookStatus.RECEIVED,
    )
    result = _record_and_dispatch(db, inbox, [str(c.id) for c in connections])
    return {"status": result, "event": x_github_event or ""}


@router.post("/webhooks/slack")
async def slack_webhook(
    request: Request,
    x_slack_signature: str | None = Header(default=None),
    x_slack_request_timestamp: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    body = await request.body()
    settings = get_settings()
    if not verify_slack_signature(
        settings.slack_signing_secret,
        body,
        x_slack_signature,
        x_slack_request_timestamp,
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid signature"
        )

    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid JSON body"
        ) from exc
    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid event payload"
        )

    if payload.get("type") == "url_verification":
        challenge = payload.get("challenge")
        if not isinstance(challenge, str):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="missing Slack URL verification challenge",
            )
        return {"challenge": challenge}
    if payload.get("type") != "event_callback":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="unsupported Slack event"
        )

    event_id = payload.get("event_id")
    if not isinstance(event_id, str) or not event_id or len(event_id) > 200:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="missing Slack event id"
        )

    connections = []
    team_id = payload.get("team_id")
    if isinstance(team_id, str):
        connections = db.scalars(
            select(ProviderConnection)
            .where(
                ProviderConnection.provider == Provider.SLACK,
                ProviderConnection.external_workspace_id == team_id,
                ProviderConnection.status.in_((ConnectionStatus.ACTIVE, ConnectionStatus.DEGRADED)),
            )
        ).all()
    connection = connections[0] if len(connections) == 1 else None
    inbox = WebhookInbox(
        tenant_id=connection.tenant_id if connection else None,
        connection_id=connection.id if connection else None,
        provider=Provider.SLACK,
        delivery_id=event_id,
        signature_valid=True,
        payload_hash=hashlib.sha256(body).hexdigest(),
        status=WebhookStatus.RECEIVED,
    )
    result = _record_and_dispatch(db, inbox, [str(c.id) for c in connections])
    return {"status": result}
