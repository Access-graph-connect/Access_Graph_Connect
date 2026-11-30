import hmac
import uuid
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import parse_qs

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Tenant, TenantMembership, UserAccount, UserSession
from app.db.session import get_db
from app.security.accounts import SESSION_COOKIE, token_hash

__all__ = ["get_db", "get_tenant_id", "get_user_session", "require_csrf"]


def get_user_session(request: Request, db: Session = Depends(get_db)) -> UserSession:
    token = request.cookies.get(SESSION_COOKIE)
    if not token or len(token) > 200:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="login required")
    session = db.get(UserSession, token_hash(token))
    if session is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="login required")
    expiry = session.expires_at
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=UTC)
    user = db.get(UserAccount, session.user_id)
    if expiry <= datetime.now(UTC) or user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="login required")
    return session


async def require_csrf(request: Request, session: UserSession = Depends(get_user_session)) -> None:
    token = request.headers.get("X-CSRF-Token")
    if not token and request.headers.get("content-type", "").startswith(
        "application/x-www-form-urlencoded"
    ):
        body = await request.body()
        if len(body) <= 8192:
            values = parse_qs(body.decode("utf-8", errors="replace"))
            token = values.get("csrf_token", [None])[0]
    if not token or not hmac.compare_digest(token, session.csrf_token):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="invalid CSRF token")


async def get_tenant_id(
    request: Request,
    session: UserSession = Depends(get_user_session),
    db: Session = Depends(get_db),
    x_tenant_id: Annotated[uuid.UUID | None, Header(alias="X-Tenant-ID")] = None,
) -> uuid.UUID:
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        await require_csrf(request, session)
    tenant_id = x_tenant_id or session.selected_tenant_id
    if tenant_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="select an organization")
    membership = db.scalar(
        select(TenantMembership).where(
            TenantMembership.user_id == session.user_id,
            TenantMembership.tenant_id == tenant_id,
        )
    )
    if membership is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="organization access denied")
    user = db.get(UserAccount, session.user_id)
    tenant = db.get(Tenant, tenant_id)
    if user.is_demo and (tenant is None or not tenant.is_demo):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="demo account is isolated")
    return tenant_id
