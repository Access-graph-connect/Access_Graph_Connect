"""Celery tasks: scheduled/triggered syncs run through the sync engine."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import or_, select

from app.db.models import ProviderConnection
from app.db.session import session_scope
from app.enums import ConnectionStatus, Provider, SyncTrigger
from app.sync.celery_app import celery_app
from app.sync.service import SyncAlreadyRunning, SyncDeferred, SyncNotRunnable, run_sync


@celery_app.task
def ping() -> str:
    return "pong"


@celery_app.task(name="sync.schedule_connections")
def schedule_connections() -> int:
    """Enqueue enabled live connections; never schedule simulated fixtures."""
    with session_scope() as db:
        connection_ids = list(
            db.scalars(
                select(ProviderConnection.id).where(
                    ProviderConnection.provider.in_((Provider.GITHUB, Provider.SLACK)),
                    ProviderConnection.status.in_(
                        (ConnectionStatus.ACTIVE, ConnectionStatus.DEGRADED)
                    ),
                    or_(
                        ProviderConnection.sync_not_before.is_(None),
                        ProviderConnection.sync_not_before <= datetime.now(UTC),
                    ),
                )
            ).all()
        )
    for connection_id in connection_ids:
        run_connection_sync.delay(str(connection_id), SyncTrigger.SCHEDULE.value)
    return len(connection_ids)


@celery_app.task(name="sync.run_connection")
def run_connection_sync(connection_id: str, trigger: str = "schedule") -> str:
    """Run a sync for one connection. Returns the resulting SyncRun status."""
    with session_scope() as db:
        connection = db.get(ProviderConnection, uuid.UUID(connection_id))
        if connection is None:
            return "connection_not_found"
        if connection.status not in (
            ConnectionStatus.ACTIVE, ConnectionStatus.DEGRADED,
        ):
            return "connection_not_schedulable"
        try:
            run = run_sync(db, connection, trigger=SyncTrigger(trigger))
        except SyncAlreadyRunning:
            return "already_running"
        except SyncDeferred:
            return "rate_limited"
        except SyncNotRunnable:
            return "connection_not_schedulable"
        return run.status.value
