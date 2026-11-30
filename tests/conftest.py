import os
import tempfile
from pathlib import Path

import pytest

# Point the app at a throwaway SQLite database before any app module reads
# settings. Migrations and models use portable types so this matches the
# PostgreSQL deployment schema.
_TEST_DB_DIR = Path(tempfile.mkdtemp(prefix="agc-tests-"))
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB_DIR / 'test.db'}"
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/15")


@pytest.fixture(scope="session", autouse=True)
def _migrate_shared_db():
    from alembic import command
    from alembic.config import Config

    command.upgrade(Config("alembic.ini"), "head")


@pytest.fixture
def authenticate():
    import uuid

    from app.db.models import Tenant, TenantMembership, UserAccount
    from app.db.session import session_scope
    from app.security.accounts import SESSION_COOKIE, new_session

    clients = []

    def create(client, tenant_id):
        client.cookies.clear()
        clients.append(client)
        with session_scope() as db:
            if db.get(Tenant, tenant_id) is None:
                db.add(Tenant(id=tenant_id, name=f"auth-test-{uuid.uuid4().hex}"))
            user = UserAccount(username=f"user-{uuid.uuid4().hex}", password_hash="unused")
            db.add(user)
            db.flush()
            db.add(TenantMembership(user_id=user.id, tenant_id=tenant_id))
            db.flush()
            token, session = new_session(db, user)
            csrf = session.csrf_token
        client.cookies.set(SESSION_COOKIE, token)
        return {"X-CSRF-Token": csrf}

    yield create
    for client in clients:
        client.cookies.clear()

