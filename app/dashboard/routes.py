"""Read-only operations dashboard (server-rendered).

Designed for non-technical viewers: plain-language labels, no jargon.
Every number is tenant-scoped and traceable to a provider source.
"""

from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_user_session
from app.db.models import (
    AccessRecord,
    Application,
    Identity,
    ProviderConnection,
    Resource,
    SyncRun,
    Tenant,
    TenantMembership,
    UserAccount,
)
from app.config import get_settings
from app.enums import IdentityKind, Provider, RecordSource, SyncStatus

_TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
# Disable the template cache: its LRU key can break on unhashable context.
_TEMPLATES.env.cache = None

router = APIRouter(tags=["dashboard"])


def _time_ago(dt: datetime | None) -> str:
    if dt is None:
        return "never"
    now = datetime.now(UTC)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    seconds = int((now - dt).total_seconds())
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 86400:
        return f"{seconds // 3600} hr ago"
    return f"{seconds // 86400} days ago"


_TEMPLATES.env.filters["time_ago"] = _time_ago


@router.get("/dashboard", response_class=HTMLResponse)
def dashboard(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    mode: Annotated[str, Query()] = "live",
    section: Annotated[str, Query()] = "overview",
    q: Annotated[str, Query(max_length=100)] = "",
    page: Annotated[int, Query(ge=1)] = 1,
    provider: Annotated[str, Query()] = "all",
) -> Response:
    try:
        session = get_user_session(request, db)
    except HTTPException as exc:
        if exc.status_code == 401:
            return RedirectResponse("/login", status_code=303)
        raise
    tenant_id = session.selected_tenant_id
    if tenant_id is None or db.get(TenantMembership, (session.user_id, tenant_id)) is None:
        return RedirectResponse("/organizations", status_code=303)
    tenant = db.get(Tenant, tenant_id)
    user = db.get(UserAccount, session.user_id)
    if user.is_demo and (tenant is None or not tenant.is_demo):
        return RedirectResponse("/organizations", status_code=303)
    if mode not in {"live", "simulated"}:
        raise HTTPException(status_code=400, detail="invalid data mode")
    sections = {
        "overview", "integrations", "identities", "applications", "resources",
        "permissions", "sync", "health", "settings",
    }
    if section not in sections:
        raise HTTPException(status_code=400, detail="invalid dashboard section")
    if provider not in {"all", "github", "slack", "notion"}:
        raise HTTPException(status_code=400, detail="invalid provider filter")
    simulated = mode == "simulated"
    connections = list(
        db.scalars(
            select(ProviderConnection).where(
                ProviderConnection.tenant_id == tenant_id,
                ProviderConnection.provider == Provider.NOTION if simulated
                else ProviderConnection.provider != Provider.NOTION,
            )
        ).all()
    )

    sources_by_connection: dict[str, set[RecordSource]] = {}
    for model in (Identity, Application, Resource, AccessRecord):
        for connection_id, source in db.execute(
            select(model.connection_id, model.source).where(
                model.tenant_id == tenant_id,
                model.source == RecordSource.FIXTURE if simulated
                else model.source != RecordSource.FIXTURE,
            )
        ):
            sources_by_connection.setdefault(str(connection_id), set()).add(source)

    data_sources: dict[str, str] = {}
    for connection in connections:
        sources = sources_by_connection.get(str(connection.id), set())
        has_fixture = RecordSource.FIXTURE in sources
        has_live = bool(sources - {RecordSource.FIXTURE})
        if has_fixture and has_live:
            data_sources[str(connection.id)] = "Mixed sources"
        elif has_fixture:
            data_sources[str(connection.id)] = "Simulated data"
        elif has_live:
            data_sources[str(connection.id)] = "Live provider data"
        else:
            data_sources[str(connection.id)] = "No inventory yet"

    # Latest sync run per connection for freshness/status display.
    # Keyed by str(id) so Jinja2 dict lookups work cleanly.
    latest_runs: dict[str, SyncRun] = {}
    last_success: dict[str, SyncRun] = {}
    for run in db.scalars(
        select(SyncRun)
        .where(
            SyncRun.tenant_id == tenant_id,
            SyncRun.provider == Provider.NOTION if simulated
            else SyncRun.provider != Provider.NOTION,
        )
        .order_by(SyncRun.started_at.desc())
    ).all():
        latest_runs.setdefault(str(run.connection_id), run)
        if run.status == SyncStatus.SUCCEEDED:
            last_success.setdefault(str(run.connection_id), run)

    def count(model, stale: bool = False) -> int:
        return db.scalar(
            select(func.count())
            .select_from(model)
            .where(
                model.tenant_id == tenant_id, model.is_stale.is_(stale),
                model.source == RecordSource.FIXTURE if simulated
                else model.source != RecordSource.FIXTURE,
            )
        ) or 0

    stats = {
        "people": count(Identity),
        "applications": count(Application),
        "resources": count(Resource),
        "access_rules": count(AccessRecord),
        "stale": (
            count(Identity, stale=True)
            + count(Application, stale=True)
            + count(Resource, stale=True)
            + count(AccessRecord, stale=True)
        ),
    }

    recent_runs = list(
        db.scalars(
            select(SyncRun)
            .where(
                SyncRun.tenant_id == tenant_id,
                SyncRun.provider == Provider.NOTION if simulated
                else SyncRun.provider != Provider.NOTION,
            )
            .order_by(SyncRun.started_at.desc())
            .limit(10)
        ).all()
    )

    connection_counts = {}
    connection_ids = [c.id for c in connections]
    for label, model in (
        ("identities", Identity), ("applications", Application),
        ("resources", Resource), ("permissions", AccessRecord),
    ):
        for connection_id, total in db.execute(
            select(model.connection_id, func.count()).where(
                model.connection_id.in_(connection_ids), model.is_stale.is_(False),
                model.source == RecordSource.FIXTURE if simulated
                else model.source != RecordSource.FIXTURE,
            ).group_by(model.connection_id)
        ):
            connection_counts.setdefault(str(connection_id), {})[label] = total
    for connection_id, total in db.execute(
        select(Identity.connection_id, func.count()).where(
            Identity.connection_id.in_(connection_ids), Identity.is_stale.is_(False),
            Identity.kind.in_((IdentityKind.BOT, IdentityKind.SERVICE)),
            Identity.source == RecordSource.FIXTURE if simulated
            else Identity.source != RecordSource.FIXTURE,
        ).group_by(Identity.connection_id)
    ):
        connection_counts.setdefault(str(connection_id), {})["bots"] = total
    for connection_id, total in db.execute(
        select(Identity.connection_id, func.count()).where(
            Identity.connection_id.in_(connection_ids), Identity.is_stale.is_(False),
            Identity.kind == IdentityKind.HUMAN,
            Identity.source == RecordSource.FIXTURE if simulated
            else Identity.source != RecordSource.FIXTURE,
        ).group_by(Identity.connection_id)
    ):
        connection_counts.setdefault(str(connection_id), {})["users"] = total

    freshness = {}
    for connection in connections:
        run = latest_runs.get(str(connection.id))
        if run is None:
            freshness[str(connection.id)] = "not synced"
        elif run.status != SyncStatus.SUCCEEDED:
            freshness[str(connection.id)] = run.status.value
        else:
            finished = run.finished_at or run.started_at
            if finished.tzinfo is None:
                finished = finished.replace(tzinfo=UTC)
            age = (datetime.now(UTC) - finished).total_seconds()
            freshness[str(connection.id)] = (
                "fresh" if age <= 2 * get_settings().sync_interval_seconds else "stale"
            )

    record_models = {
        "identities": (Identity, Identity.display_name),
        "applications": (Application, Application.name),
        "resources": (Resource, Resource.name),
        "permissions": (AccessRecord, AccessRecord.permission),
    }
    records = []
    has_next = False
    if section in record_models:
        model, search_column = record_models[section]
        query = select(model).where(
            model.tenant_id == tenant_id, model.is_stale.is_(False),
            model.source == RecordSource.FIXTURE if simulated
            else model.source != RecordSource.FIXTURE,
        )
        if q:
            query = query.where(search_column.ilike(f"%{q}%"))
        if provider != "all":
            query = query.where(model.provider == Provider(provider))
        records = list(db.scalars(
            query.order_by(search_column, model.id).offset((page - 1) * 50).limit(51)
        ).all())
        has_next = len(records) > 50
        records = records[:50]

    response = _TEMPLATES.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "tenant_id": tenant_id,
            "connections": connections,
            "data_sources": data_sources,
            "latest_runs": latest_runs,
            "stats": stats,
            "recent_runs": recent_runs,
            "mode": mode,
            "csrf_token": session.csrf_token,
            "tenant_name": tenant.name if tenant else "Organization",
            "is_demo": tenant.is_demo if tenant else False,
            "section": section,
            "connection_counts": connection_counts,
            "connected_providers": {c.provider.value for c in connections},
            "last_success": last_success,
            "freshness": freshness,
            "records": records,
            "q": q,
            "page": page,
            "has_next": has_next,
            "provider": provider,
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return response
