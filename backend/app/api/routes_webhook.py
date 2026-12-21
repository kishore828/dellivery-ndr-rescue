"""TMS webhook receiver (optional companion to polling)."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ..db import get_db
from ..ingest.poller import process_webhook_payload
from ..services import get_or_create_default_tenant

log = logging.getLogger("api.webhook")
router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


@router.post("/tms")
async def tms_webhook(request: Request, db: Session = Depends(get_db)):
    try:
        payload = await request.json()
    except Exception:
        return {"ok": False, "detail": "bad payload"}
    tenant = get_or_create_default_tenant(db)
    try:
        created = process_webhook_payload(db, tenant, payload)
    except Exception:
        log.exception("webhook processing failed")
        return {"ok": False}
    return {"ok": True, "created": created}
