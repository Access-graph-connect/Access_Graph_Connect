"""Local account password and session primitives."""

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import TenantMembership, UserAccount, UserSession

SESSION_COOKIE = "accessgraph_session"
SESSION_LIFETIME = timedelta(hours=12)


def hash_password(password: str) -> str:
    if len(password) < 12:
        raise ValueError("password must be at least 12 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, salt, digest = stored.split("$")
        if algorithm != "scrypt":
            return False
        expected = bytes.fromhex(digest)
        actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_session(db: Session, user: UserAccount) -> tuple[str, UserSession]:
    token = secrets.token_urlsafe(32)
    tenant_ids = list(
        db.scalars(
            select(TenantMembership.tenant_id)
            .where(TenantMembership.user_id == user.id)
            .order_by(TenantMembership.tenant_id)
        ).all()
    )
    session = UserSession(
        token_hash=token_hash(token),
        user_id=user.id,
        selected_tenant_id=(
            user.selected_tenant_id if user.selected_tenant_id in tenant_ids
            else tenant_ids[0] if len(tenant_ids) == 1 else None
        ),
        csrf_token=secrets.token_urlsafe(32),
        expires_at=datetime.now(UTC) + SESSION_LIFETIME,
    )
    db.add(session)
    db.flush()
    return token, session
