from fastapi import FastAPI
from starlette.middleware.base import BaseHTTPMiddleware

from app.api.routes import auth, connections, github, health, inventory, slack, sync, webhooks
from app.config import get_settings
from app.dashboard import routes as dashboard


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Add security headers to all responses."""

    async def dispatch(self, request, call_next):
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        
        settings = get_settings()
        if settings.environment.lower() in {"prod", "production"}:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains; preload"
            response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https:"
        
        return response


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="AccessGraph Connect",
        version="0.1.0",
        description=(
            "Read-only SaaS access-discovery and connector-operations platform. "
            "No revocation, remediation, or AI security agents."
        ),
    )
    
    app.add_middleware(SecurityHeadersMiddleware)
    
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(connections.router)
    app.include_router(github.router)
    app.include_router(slack.router)
    app.include_router(inventory.router)
    app.include_router(sync.router)
    app.include_router(webhooks.router)
    app.include_router(dashboard.router)
    return app


app = create_app()
