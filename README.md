# AccessGraph Connect

AccessGraph Connect is a read-only inventory of identities, applications,
resources and permissions visible to installed GitHub and Slack apps. It
does not revoke access, perform remediation, or make security decisions.

The dashboard uses local accounts and explicitly granted organization
memberships. Provider credentials are encrypted in a database-backed vault.
GitHub and Slack data are live provider observations; the Notion connector is
an isolated simulated fixture. Live and simulated views are separate.

> **Local deployment:** Compose binds the API to `127.0.0.1`. It is not a
> production deployment. Keep it private, use test organizations first, and
> never tunnel the entire API or dashboard. If callbacks require a public
> HTTPS endpoint, configure a trusted reverse proxy to expose only the exact
> callback and webhook routes listed below. The proxy must not forward other
> routes. Production use requires HTTPS, secure cookies, managed secrets,
> network controls, operational monitoring and an independent security review.

## Start the application

From PowerShell in this repository:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose up --build -d
docker compose ps
```

Compose starts PostgreSQL, Redis, the migration job, API, worker and one
Celery Beat scheduler. It preserves the database volume. Do not use
`docker compose down --volumes` unless you intend to delete that data.
Open <http://127.0.0.1:8000/>. The optional **Open isolated demo** login
uses only the simulated Notion tenant. Live integrations cannot be installed
in that tenant. Set `ENABLE_DEMO_LOGIN=false` to disable demo login.

## Create an account and organization

After starting Compose, provision users from a trusted local administrator
console. The password prompt is interactive; use a unique password of at
least 12 characters. Do not put passwords in command arguments or chat.

```powershell
docker compose exec -it api python -m app.admin create-user myuser
docker compose exec api python -m app.admin create-tenant "My organization" --owner myuser
```

Sign in at <http://127.0.0.1:8000/> and select an authorized organization
if you have more than one. The selection is stored in the server-side session;
no tenant ID is needed in the dashboard URL. To grant a user access to an
existing tenant (including one created before this upgrade), use its exact
name:

```powershell
docker compose exec api python -m app.admin grant myuser "Existing tenant name"
```

Existing tenant and inventory records are not automatically granted to
users. A tenant ID supplied to an API is not proof of authorization.

## Configure provider credentials

Edit `.env` locally. Never commit it, post its contents, or share provider
tokens, client secrets or private keys. Set a unique `SECRET_KEY` and a
Fernet `TOKEN_ENCRYPTION_KEY` before connecting providers. Generate them in
a trusted local terminal after starting Compose:

```powershell
docker compose exec api python -c "import secrets; print(secrets.token_urlsafe(32))"
docker compose exec api python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Copy the values into `.env` without sharing them. Do not regenerate an
existing encryption key: doing so makes existing credentials unreadable.
After editing configuration, recreate the services:

```powershell
docker compose up --build -d
```

### GitHub

1. Register a GitHub App for a test organization. Grant **Members: read**
   organization permission and repository **Metadata: read**; select the
   repositories to expose. The collaborator endpoint can have additional
   access restrictions; insufficient visibility produces partial data.
2. Set the GitHub App **setup URL** to
   `https://YOUR-CALLBACK-HOST/connections/github/callback`, and its user
   authorization **callback URL** to
   `https://YOUR-CALLBACK-HOST/connections/github/user-callback`. These are
   different GitHub settings. Restrict any proxy to these exact routes.
3. Configure `GITHUB_APP_ID`, `GITHUB_APP_SLUG`,
   `GITHUB_APP_PRIVATE_KEY`, `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` and
   `GITHUB_USER_REDIRECT_URI` in `.env`. The redirect URI must exactly match
   the registered user callback. Encode PEM newlines as literal `\n`.
4. Recreate Compose services, sign in, and use **Connect GitHub**. Install
   the app and authorize your GitHub user. The app verifies the user can
   access that installation and is an active organization administrator
   (or the owner of a personal installation) before saving it. The GitHub
   App needs Members: read for the organization administrator check.

The installation token is stored encrypted and renewed before expiry.
Provider-reported collaborator roles are shown, but GitHub does not
necessarily reveal whether a role was inherited. GitHub App permissions,
organization policies, repository selection and API restrictions limit
coverage. Do not grant write permissions merely to eliminate partial status.

### Slack

1. Create a Slack app in a test workspace with bot scopes `users:read`,
   `channels:read` and `groups:read`.
2. Register an exact **HTTPS** redirect URL ending in
   `/connections/slack/callback`, and set the same value as
   `SLACK_REDIRECT_URI`. Restrict any public proxy to this callback.
3. Set `SLACK_CLIENT_ID`, `SLACK_CLIENT_SECRET` and, for events,
   `SLACK_SIGNING_SECRET` in `.env`; recreate Compose services.
4. Sign in, choose **Connect Slack**, and authorize the app. No Slack token
   or connection ID needs to be entered into the dashboard.

The app sees only the workspace data allowed by its scopes and Slack
policies. Private channels not visible to the app are not covered. Slack
snapshots are therefore marked partial. Slack token rotation is not yet
supported; use a non-rotating bot token. Reauthorize if it is revoked.

## Synchronization and webhooks

Connecting a provider saves encrypted credentials and queues an initial
sync. Enabled live connections are also scheduled every 300 seconds by
default; adjust `SYNC_INTERVAL_SECONDS` in `.env`. **Sync now** queues a
manual sync. The dashboard reads stored data immediately and refreshes
overview, integrations, health and history every 30 seconds. Search and
pagination are available in inventory sections.

The sync engine uses PostgreSQL row locks to prevent concurrent syncs of
one connection. SQLite is useful for local tests but does not provide this
locking guarantee. Provider rate limits use bounded retries; a longer
provider retry time is persisted and prevents an early scheduled retry.
Failed or partial snapshots do not mark missing records stale. The last
complete checkpoint is retained; recovery reruns the full snapshot rather
than resuming individual pages. Incremental provider sync is not implemented.

GitHub installation tokens can be renewed automatically. Authentication
failures mark connections as requiring reconnection. If a callback saves a
connection but the queue is unavailable, the callback reports the failure;
the recurring scheduler will try the connection later.

For webhook-triggered sync, configure `GITHUB_WEBHOOK_SECRET` and/or
`SLACK_SIGNING_SECRET` and enable applicable provider events. Set GitHub's
webhook URL to `https://YOUR-CALLBACK-HOST/webhooks/github` and Slack's event
request URL to `https://YOUR-CALLBACK-HOST/webhooks/slack`. Signatures are
verified against the raw body and event IDs are deduplicated. A queue
failure returns an error so the provider can retry. If a delivery is
replayed after a crash between queue publication and inbox commit, it may
be queued again; the per-connection lock prevents concurrent execution.
Webhooks and the scheduler trigger full snapshots, not incremental updates.

## Dashboard and API

Overview and integration cards show connection status, source, freshness,
last complete sync, counts and recent failures. Inventory pages expose
stored identities, applications, resources and permissions with search and
pagination. **Simulated data** switches to the fixture-only view; it is
never added to live counts. Partial, stale and failed states do not imply
complete coverage. Some provider fields, including access origin, may be
unknown.

The API at <http://127.0.0.1:8000/docs> requires a valid browser session
for tenant-scoped routes. Mutating requests also require the session CSRF
token. An optional `X-Tenant-ID` is authorized against server-side
membership; it does not grant access. Health and verified callback/webhook
routes are public as necessary. Do not expose the remaining API through a
tunnel.

## Development and tests

Python 3.12+ is required. With dependencies installed in `.venv`:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

For local development without Docker, configure `DATABASE_URL` and
`REDIS_URL`, run `python -m alembic upgrade head`, start Uvicorn, a Celery
worker and exactly one Celery Beat process. PostgreSQL is required for
multi-worker locking. The tests use isolated SQLite databases and mocked
provider responses; passing tests does not validate real provider
credentials, permissions, callback hosting or production deployment.
