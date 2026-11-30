"""One-use OAuth state bound to the initiating authenticated session."""

import secrets
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import OAuthAttempt, Tenant, TenantMembership, UserAccount, UserSession
from app.security.accounts import token_hash


def create_attempt(
    db: Session, session: UserSession, tenant_id: uuid.UUID, provider: str,
    installation_id: str | None = None, pkce_verifier: str | None = None,
) -> str:
    state = secrets.token_urlsafe(32)
    db.add(OAuthAttempt(
        state_hash=token_hash(state), session_hash=session.token_hash,
        tenant_id=tenant_id, provider=provider,
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
        installation_id=installation_id, pkce_verifier=pkce_verifier,
    ))
    db.flush()
    return state


def consume_attempt(db: Session, session: UserSession, state: str, provider: str) -> OAuthAttempt:
    if not state or len(state) > 200:
        raise HTTPException(status_code=400, detail="invalid OAuth state")
    attempt = db.scalar(
        select(OAuthAttempt).where(OAuthAttempt.state_hash == token_hash(state)).with_for_update()
    )
    if attempt is None:
        raise HTTPException(status_code=400, detail="invalid OAuth state")
    expiry = attempt.expires_at
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=UTC)
    tenant = db.get(Tenant, attempt.tenant_id)
    user = db.get(UserAccount, session.user_id)
    if (
        attempt.session_hash != session.token_hash
        or attempt.provider != provider
        or expiry <= datetime.now(UTC)
        or db.get(TenantMembership, (session.user_id, attempt.tenant_id)) is None
        or tenant is None or tenant.is_demo or user is None or user.is_demo
    ):
        raise HTTPException(status_code=400, detail="invalid OAuth state")
    db.delete(attempt)
    db.flush()
    return attempt
