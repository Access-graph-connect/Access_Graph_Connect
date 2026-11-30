"""Local login and authorized organization selection."""

import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_user_session, require_csrf
from app.config import get_settings
from app.db.models import OAuthAttempt, Tenant, TenantMembership, UserAccount, UserSession
from app.security.accounts import SESSION_COOKIE, hash_password, new_session, verify_password

router = APIRouter(tags=["authentication"])
templates = Jinja2Templates(directory=str(Path(__file__).parents[2] / "dashboard" / "templates"))
_DUMMY_HASH = hash_password("not-a-real-user-password")


async def _form(request: Request) -> dict[str, list[str]]:
    if not request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
        raise HTTPException(status_code=400, detail="expected form data")
    body = await request.body()
    if len(body) > 8192:
        raise HTTPException(status_code=413, detail="form too large")
    return parse_qs(body.decode("utf-8", errors="replace"))


@router.get("/")
def root() -> RedirectResponse:
    return RedirectResponse("/dashboard", status_code=303)


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request) -> HTMLResponse:
    token = secrets.token_urlsafe(32)
    response = templates.TemplateResponse(
        request=request, name="login.html",
        context={"csrf_token": token, "error": None, "demo_enabled": get_settings().enable_demo_login},
    )
    response.set_cookie(
        "accessgraph_login_csrf", token, httponly=True, samesite="strict",
        secure=get_settings().session_cookie_secure, max_age=600,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/login")
async def login(request: Request, db: Session = Depends(get_db)) -> HTMLResponse:
    form = await _form(request)
    csrf = form.get("csrf_token", [""])[0]
    cookie = request.cookies.get("accessgraph_login_csrf", "")
    if not csrf or not cookie or not hmac.compare_digest(csrf, cookie):
        raise HTTPException(status_code=403, detail="invalid CSRF token")
    username = form.get("username", [""])[0]
    password = form.get("password", [""])[0]
    if len(username) > 200 or len(password) > 1024:
        raise HTTPException(status_code=400, detail="invalid login")
    user = db.scalar(
        select(UserAccount).where(UserAccount.username == username).with_for_update()
    )
    valid_password = verify_password(password, user.password_hash if user else _DUMMY_HASH)
    now = datetime.now(UTC)
    locked_until = user.locked_until if user else None
    if locked_until is not None and locked_until.tzinfo is None:
        locked_until = locked_until.replace(tzinfo=UTC)
    if user is None or not user.is_active or not valid_password or (locked_until and locked_until > now):
        if user is not None and (locked_until is None or locked_until <= now):
            user.failed_logins += 1
            if user.failed_logins >= 5:
                user.locked_until = now + timedelta(minutes=15)
                user.failed_logins = 0
        response = templates.TemplateResponse(
            request=request, name="login.html",
            context={"csrf_token": csrf, "error": "Login failed. Check your credentials or try later.",
                     "demo_enabled": get_settings().enable_demo_login},
            status_code=401,
        )
        response.headers["Cache-Control"] = "no-store"
        return response
    user.failed_logins = 0
    user.locked_until = None
    token, _ = new_session(db, user)
    response = RedirectResponse("/dashboard", status_code=303)
    response.set_cookie(
        SESSION_COOKIE, token, httponly=True, samesite="lax",
        secure=get_settings().session_cookie_secure, max_age=12 * 60 * 60,
    )
    response.delete_cookie("accessgraph_login_csrf")
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/demo")
async def demo_login(request: Request, db: Session = Depends(get_db)) -> RedirectResponse:
    if not get_settings().enable_demo_login:
        raise HTTPException(status_code=404, detail="demo login disabled")
    form = await _form(request)
    csrf = form.get("csrf_token", [""])[0]
    cookie = request.cookies.get("accessgraph_login_csrf", "")
    if not csrf or not cookie or not hmac.compare_digest(csrf, cookie):
        raise HTTPException(status_code=403, detail="invalid CSRF token")
    from app.demo import provision_demo

    try:
        tenant_id, _, _ = provision_demo()
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    username = "__accessgraph_demo__"
    user = db.scalar(select(UserAccount).where(UserAccount.username == username))
    if user is None:
        user = UserAccount(
            username=username, password_hash=hash_password(secrets.token_urlsafe(32)),
            is_demo=True,
        )
        db.add(user)
        db.flush()
    elif not user.is_demo or not user.is_active:
        raise HTTPException(status_code=409, detail="demo account is not available")
    if db.get(TenantMembership, (user.id, tenant_id)) is None:
        db.add(TenantMembership(user_id=user.id, tenant_id=tenant_id))
        db.flush()
    token, session = new_session(db, user)
    session.selected_tenant_id = tenant_id
    response = RedirectResponse("/dashboard?mode=simulated", status_code=303)
    response.set_cookie(
        SESSION_COOKIE, token, httponly=True, samesite="lax",
        secure=get_settings().session_cookie_secure, max_age=12 * 60 * 60,
    )
    response.delete_cookie("accessgraph_login_csrf")
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/organizations", response_class=HTMLResponse)
def organizations(
    request: Request,
    session: UserSession = Depends(get_user_session),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    user = db.get(UserAccount, session.user_id)
    query = select(Tenant).join(
        TenantMembership, Tenant.id == TenantMembership.tenant_id
    ).where(TenantMembership.user_id == session.user_id)
    if user.is_demo:
        query = query.where(Tenant.is_demo.is_(True))
    tenants = db.scalars(query.order_by(Tenant.name)).all()
    response = templates.TemplateResponse(
        request=request, name="organizations.html",
        context={"tenants": tenants, "csrf_token": session.csrf_token},
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/organizations")
async def select_organization(
    request: Request,
    session: UserSession = Depends(get_user_session),
    db: Session = Depends(get_db),
    _csrf: None = Depends(require_csrf),
) -> RedirectResponse:
    form = await _form(request)
    try:
        tenant_id = uuid.UUID(form.get("tenant_id", [""])[0])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid organization") from exc
    if db.get(TenantMembership, (session.user_id, tenant_id)) is None:
        raise HTTPException(status_code=403, detail="organization access denied")
    user = db.get(UserAccount, session.user_id)
    tenant = db.get(Tenant, tenant_id)
    if user.is_demo and (tenant is None or not tenant.is_demo):
        raise HTTPException(status_code=403, detail="demo account is isolated")
    session.selected_tenant_id = tenant_id
    user.selected_tenant_id = tenant_id
    return RedirectResponse("/dashboard", status_code=303)


@router.post("/logout")
def logout(
    session: UserSession = Depends(get_user_session),
    db: Session = Depends(get_db),
    _csrf: None = Depends(require_csrf),
) -> RedirectResponse:
    for attempt in db.scalars(select(OAuthAttempt).where(OAuthAttempt.session_hash == session.token_hash)):
        db.delete(attempt)
    db.delete(session)
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    return response
