from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, inspect, text

EXPECTED_TABLES = {
    "tenants",
    "provider_connections",
    "identities",
    "applications",
    "resources",
    "access_records",
    "sync_runs",
    "sync_cursors",
    "webhook_inbox",
    "connector_events",
    "credential_vault",
    "user_accounts",
    "tenant_memberships",
    "user_sessions",
    "oauth_attempts",
    "github_installation_assignments",
}


def test_alembic_upgrade_head_creates_schema(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "migrations.db"
    url = f"sqlite:///{db_path}"
    monkeypatch.setenv("DATABASE_URL", url)

    from app.config import get_settings

    get_settings.cache_clear()
    try:
        command.upgrade(Config("alembic.ini"), "head")
    finally:
        get_settings.cache_clear()

    tables = set(inspect(create_engine(url)).get_table_names())
    assert EXPECTED_TABLES <= tables
    columns = {column["name"] for column in inspect(create_engine(url)).get_columns(
        "provider_connections"
    )}
    assert "credential_expires_at" in columns
    assert "sync_not_before" in columns


def test_upgrade_preserves_existing_tenants_and_connections(tmp_path, monkeypatch) -> None:
    url = f"sqlite:///{tmp_path / 'old-schema.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        config = Config("alembic.ini")
        command.upgrade(config, "4f52c9a1d837")
        engine = create_engine(url)
        with engine.begin() as connection:
            connection.execute(text(
                "INSERT INTO tenants (id,name,created_at,updated_at) "
                "VALUES ('11111111111111111111111111111111','Existing','2026-01-01','2026-01-01')"
            ))
            connection.execute(text(
                "INSERT INTO provider_connections "
                "(id,tenant_id,provider,external_workspace_id,scopes,status,settings,created_at,updated_at) "
                "VALUES ('22222222222222222222222222222222','11111111111111111111111111111111',"
                "'GITHUB','42','[]','ACTIVE','{}','2026-01-01','2026-01-01')"
            ))
        command.upgrade(config, "head")
        with engine.connect() as connection:
            assert connection.execute(text("SELECT name,is_demo FROM tenants")).one() == ("Existing", 0)
            assert connection.execute(text(
                "SELECT external_workspace_id,status FROM provider_connections"
            )).one() == ("42", "ACTIVE")
    finally:
        get_settings.cache_clear()


def test_upgrade_encrypts_legacy_plaintext_credentials(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "legacy-credentials.db"
    url = f"sqlite:///{db_path}"
    encryption_key = Fernet.generate_key().decode()
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", encryption_key)

    from app.config import get_settings

    get_settings.cache_clear()
    try:
        config = Config("alembic.ini")
        command.upgrade(config, "ded29c766a20")
        engine = create_engine(url)
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO credential_vault "
                    "(id, ciphertext, encrypted, created_at, revoked_at) "
                    "VALUES (:id, :ciphertext, :encrypted, :created_at, NULL)"
                ),
                {
                    "id": "a3935807530048d383ea62a55b3dcba9",
                    "ciphertext": "legacy-secret",
                    "encrypted": False,
                    "created_at": "2026-01-01T00:00:00",
                },
            )
        command.upgrade(config, "head")
        with engine.connect() as connection:
            encrypted, ciphertext = connection.execute(
                text(
                    "SELECT encrypted, ciphertext FROM credential_vault WHERE id = :id"
                ),
                {"id": "a3935807530048d383ea62a55b3dcba9"},
            ).one()
        assert bool(encrypted)
        assert (
            Fernet(encryption_key.encode()).decrypt(ciphertext.encode())
            == b"legacy-secret"
        )
    finally:
        get_settings.cache_clear()
