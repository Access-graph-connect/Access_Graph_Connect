"""Sync triggers and run history, tenant-scoped."""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_tenant_id
from app.api.schemas import SyncRunOut
from app.db.models import ProviderConnection, SyncRun
from app.enums import ConnectionStatus, SyncTrigger
from app.sync.dispatch import SyncQueueError, publish_sync
from app.sync.service import SyncAlreadyRunning, SyncDeferred, SyncNotRunnable, run_sync

router = APIRouter(tags=["sync"])


@router.post("/sync/{connection_id}/enqueue", status_code=status.HTTP_202_ACCEPTED)
def enqueue_sync(
    connection_id: uuid.UUID,
    tenant_id: uuid.UUID = Depends(get_tenant_id),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    connection = db.get(ProviderConnection, connection_id)
    if connection is None or connection.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="connection not found")
    if connection.status in (ConnectionStatus.DISABLED, ConnectionStatus.RECONNECT_REQUIRED):
        raise HTTPException(status_code=409, detail="connection must be enabled or reconnected")
    not_before = connection.sync_not_before
    if not_before is not None:
        if not_before.tzinfo is None:
            not_before = not_before.replace(tzinfo=UTC)
        if not_before > datetime.now(UTC):
            raise HTTPException(status_code=429, detail="provider rate-limit retry time has not elapsed")
    try:
        publish_sync(str(connection.id), SyncTrigger.MANUAL)
    except SyncQueueError as exc:
        raise HTTPException(status_code=503, detail="sync queue is unavailable") from exc
    return {"status": "queued"}


@router.post("/sync/{connection_id}", response_model=SyncRunOut)
def trigger_sync(
    connection_id: uuid.UUID,
    tenant_id: uuid.UUID = Depends(get_tenant_id),
    db: Session = Depends(get_db),
) -> SyncRun:
    connection = db.get(ProviderConnection, connection_id)
    if connection is None or connection.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="connection not found"
        )
    try:
        return run_sync(db, connection, trigger=SyncTrigger.MANUAL)
    except SyncAlreadyRunning as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="sync already running"
        ) from exc
    except SyncDeferred as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="provider rate-limit retry time has not elapsed",
        ) from exc
    except SyncNotRunnable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/sync-runs", response_model=list[SyncRunOut])
def list_sync_runs(
    tenant_id: uuid.UUID = Depends(get_tenant_id),
    db: Session = Depends(get_db),
) -> list[SyncRun]:
    return list(
        db.scalars(
            select(SyncRun)
            .where(SyncRun.tenant_id == tenant_id)
            .order_by(SyncRun.started_at.desc())
        ).all()
    )
