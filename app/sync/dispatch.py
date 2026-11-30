"""Publish sync requests only after their database records are committed."""

from kombu.exceptions import OperationalError
from sqlalchemy.orm import Session

from app.db.models import ProviderConnection
from app.enums import SyncTrigger
from app.sync.tasks import run_connection_sync


class SyncQueueError(RuntimeError):
    pass


def publish_sync(connection_id: str, trigger: SyncTrigger) -> None:
    try:
        run_connection_sync.delay(connection_id, trigger.value)
    except (OperationalError, ConnectionError, OSError) as exc:
        raise SyncQueueError("sync queue is unavailable") from exc


def commit_and_publish_initial(db: Session, connection: ProviderConnection) -> None:
    connection_id = str(connection.id)
    db.commit()
    publish_sync(connection_id, SyncTrigger.SCHEDULE)
