import logging
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from .api import admin, auth, dashboard, integrations, loads, policy, processing
from .api.deps import rate_limit
from .config import get_settings

log = logging.getLogger("api")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Existing organizations pick up LLM_* / TRUCKSTOP_* values added to .env since the last start."""
    from .db import session_scope
    from .services.env_defaults import seed_all_orgs
    try:
        with session_scope() as db:
            seed_all_orgs(db)
    except Exception:  # never block startup (e.g. migrations not applied yet)
        log.exception("could not apply env defaults")
    yield


app = FastAPI(title="Freight Load Posting Automation", version="1.0.0", lifespan=lifespan)
s = get_settings()
app.add_middleware(CORSMiddleware, allow_origins=[s.frontend_url], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

for r in (auth.router, loads.router, dashboard.router, integrations.router, policy.router, processing.router, admin.router):
    app.include_router(r, prefix="/api", dependencies=[Depends(rate_limit)])


@app.get("/api/health")
def health():
    return {"ok": True}


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    log.exception("unhandled error on %s", request.url.path)  # details stay in server logs only
    return JSONResponse({"detail": "Internal server error"}, status_code=500)
