"""FastAPI application factory."""
from __future__ import annotations

import logging
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

# Minimal valid 16x16 ICO (transparent 1x1 32-bit BGRA embedded in ICO container)
_FAVICON_ICO = (
    b"\x00\x00\x01\x00\x01\x00\x01\x01\x00\x00\x01\x00 \x00(\x00\x00\x00\x16\x00\x00\x00"
    b"(\x00\x00\x00\x01\x00\x00\x00\x02\x00\x00\x00\x01\x00 \x00\x00\x00\x00\x00\x08\x00\x00\x00"
    b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b"\xf9\x73\x16\xff\x00\x00\x00\x00"
)

from .config import settings
from .db import ping

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

app = FastAPI(
    title="Dellivery NDR Rescue",
    version="1.0.0",
    description="Automated multilingual NDR rescue with reliable TMS write-back",
)

# CORS: the UI is served same-origin; JSON APIs stay usable from curl/eval tools.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "OPTIONS"],
    allow_headers=["Content-Type"],
)

from .api import routes_chat, routes_eval, routes_ops, routes_webhook  # noqa: E402

app.include_router(routes_chat.router)
app.include_router(routes_ops.router)
app.include_router(routes_eval.router)
app.include_router(routes_webhook.router)


@app.get("/healthz")
def healthz():
    return {"status": "ok", "db": ping(), "eval_enabled": settings.eval_enabled}


@app.get("/readyz")
def readyz():
    db_ok = ping()
    if not db_ok:
        return {"status": "degraded", "db": False}
    return {"status": "ready", "db": True, "eval_enabled": settings.eval_enabled}


# ---- static frontend (customer chat + ops console) -------------------------
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
if os.path.isdir(STATIC_DIR):
    app.mount("/chat-static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return Response(content=_FAVICON_ICO, media_type="image/x-icon",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/")
def index():
    from fastapi.responses import FileResponse
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.get("/chat")
def chat_page():
    from fastapi.responses import FileResponse
    return FileResponse(os.path.join(STATIC_DIR, "chat.html"))


@app.get("/ops")
@app.get("/ops/{path:path}")
def ops_page(path: str = ""):
    from fastapi.responses import FileResponse
    return FileResponse(os.path.join(STATIC_DIR, "ops.html"))


# ---- background processing --------------------------------------------------
from .scheduler import start_background_tasks  # noqa: E402


@app.on_event("startup")
async def on_startup():
    # idempotent schema guard for environments without a migration step
    # (Alembic is the canonical path; see docker-compose / alembic.ini)
    from .db import Base, engine
    from sqlalchemy import inspect as _inspect, text as _text
    try:
        insp = _inspect(engine)
        tables = insp.get_table_names()
        if "tenants" not in tables:
            Base.metadata.create_all(engine)
        else:
            with engine.begin() as conn:
                if "shipments" in tables:
                    cols = {c["name"] for c in insp.get_columns("shipments")}
                    if "addr_landmark" not in cols:
                        conn.execute(_text(
                            "ALTER TABLE shipments ADD COLUMN addr_landmark VARCHAR(200) DEFAULT ''"
                        ))
                if "ai_usage" in tables:
                    cols = {c["name"] for c in insp.get_columns("ai_usage")}
                    if "latency_ms" not in cols:
                        conn.execute(_text(
                            "ALTER TABLE ai_usage ADD COLUMN latency_ms INTEGER DEFAULT 0"
                        ))
    except Exception:
        logging.getLogger("startup").warning("schema guard skipped", exc_info=True)
    start_background_tasks(app)
