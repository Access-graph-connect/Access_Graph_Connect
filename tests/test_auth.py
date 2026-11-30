import re
import uuid

from fastapi.testclient import TestClient

from app.db.models import Tenant, TenantMembership, UserAccount
from app.db.session import session_scope
from app.main import app
from app.config import get_settings
from app.security.accounts import SESSION_COOKIE, hash_password, token_hash
from app.db.models import UserSession


def test_login_and_selected_organization_authorization() -> None:
    client = TestClient(app)
    tenant_id = uuid.uuid4()
    username = f"login-{uuid.uuid4().hex}"
    with session_scope() as db:
        db.add(Tenant(id=tenant_id, name=f"auth-{tenant_id}"))
        user = UserAccount(username=username, password_hash=hash_password("test password 123"))
        db.add(user)
        db.flush()
        db.add(TenantMembership(user_id=user.id, tenant_id=tenant_id))

    login = client.get("/login")
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', login.text).group(1)
    result = client.post(
        "/login", data={"username": username, "password": "test password 123", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert result.status_code == 303
    assert "httponly" in result.headers["set-cookie"].lower()
    assert client.get("/dashboard").status_code == 200
    assert client.get("/connections").status_code == 200
    assert client.get("/connections", headers={"X-Tenant-ID": str(uuid.uuid4())}).status_code == 403
    assert client.post("/sync/" + str(uuid.uuid4())).status_code == 403


def test_login_requires_csrf_cookie() -> None:
    client = TestClient(app)
    result = client.post("/login", data={"username": "x", "password": "x", "csrf_token": "x"})
    assert result.status_code == 403


def test_dashboard_requires_login() -> None:
    client = TestClient(app)
    result = client.get("/dashboard", follow_redirects=False)
    assert result.status_code == 303
    assert result.headers["location"] == "/login"


def test_demo_account_cannot_access_live_tenant_even_with_membership(monkeypatch) -> None:
    monkeypatch.setenv("ENABLE_DEMO_LOGIN", "true")
    get_settings.cache_clear()
    client = TestClient(app)
    live_tenant = uuid.uuid4()
    try:
        login = client.get("/login")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', login.text).group(1)
        response = client.post("/demo", data={"csrf_token": csrf}, follow_redirects=False)
        assert response.status_code == 303
        token = client.cookies.get(SESSION_COOKIE)
        with session_scope() as db:
            session = db.get(UserSession, token_hash(token))
            db.add(Tenant(id=live_tenant, name=f"live-{live_tenant}"))
            db.add(TenantMembership(user_id=session.user_id, tenant_id=live_tenant))
            csrf_token = session.csrf_token
        assert client.get(
            "/connections", headers={"X-Tenant-ID": str(live_tenant)}
        ).status_code == 403
        assert client.post(
            "/connections/github/start", headers={"X-CSRF-Token": csrf_token}
        ).status_code == 403
    finally:
        get_settings.cache_clear()


def test_selected_organization_persists_but_membership_is_rechecked() -> None:
    client = TestClient(app)
    tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4()
    username = f"multi-{uuid.uuid4().hex}"
    with session_scope() as db:
        db.add_all([
            Tenant(id=tenant_a, name=f"A-{tenant_a}"),
            Tenant(id=tenant_b, name=f"B-{tenant_b}"),
        ])
        user = UserAccount(username=username, password_hash=hash_password("test password 123"))
        db.add(user)
        db.flush()
        user_id = user.id
        db.add_all([
            TenantMembership(user_id=user.id, tenant_id=tenant_a),
            TenantMembership(user_id=user.id, tenant_id=tenant_b),
        ])

    def sign_in():
        page = client.get("/login")
        login_csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        return client.post(
            "/login", data={"username": username, "password": "test password 123", "csrf_token": login_csrf},
            follow_redirects=False,
        )

    assert sign_in().status_code == 303
    organizations = client.get("/organizations")
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', organizations.text).group(1)
    assert client.post(
        "/organizations", data={"csrf_token": csrf, "tenant_id": str(tenant_b)},
        follow_redirects=False,
    ).status_code == 303
    assert client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
    assert sign_in().status_code == 303
    assert f"B-{tenant_b}" in client.get("/dashboard").text

    with session_scope() as db:
        db.delete(db.get(TenantMembership, (user_id, tenant_b)))
    assert client.get("/dashboard", follow_redirects=False).headers["location"] == "/organizations"
