"""Judge evaluation endpoints — payload contracts preserved EXACTLY.

POST /api/eval/conversations          {awb, tms_api_key}
  -> {conversation_id, messages:[{text}]}

POST /api/eval/conversations/{id}/messages   {text}
  -> {messages:[{text}]}

The second endpoint processes the message and completes the TMS write-back
synchronously before responding (no background-only queuing).

Safety: EVAL_ENABLED gate, judge keys never logged (hash only), per-IP abuse
protection sized generously so normal evaluation traffic is never blocked,
and tenants are isolated per supplied key.
"""
from __future__ import annotations

import logging
import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models
from ..config import settings
from ..conversation import orchestrator
from ..db import get_db
from ..ingest.poller import process_ndr_payload
from ..safety import masking
from ..services import client_for_key, get_or_create_judge_tenant
from ..tms.client import TmsAuthError, TmsError

log = logging.getLogger("api.eval")
router = APIRouter(prefix="/api/eval", tags=["eval"])


def _require_eval_enabled():
    if not settings.eval_enabled:
        raise HTTPException(status_code=403,
                            detail="evaluation endpoints disabled "
                                   "(set EVAL_ENABLED=true)")


# ---- light abuse protection (per-IP sliding window, generous limits) --------
_rl_lock = threading.Lock()
_rl_hits: dict[str, list[float]] = {}


def _rate_check(ip: str, limit_per_min: int, burst: int):
    now = time.monotonic()
    with _rl_lock:
        hits = [t for t in _rl_hits.get(ip, []) if now - t < 60.0]
        if len(hits) >= limit_per_min:
            raise HTTPException(status_code=429, detail="too many requests")
        if len(hits) >= burst and hits and now - hits[-1] < 1.0:
            raise HTTPException(status_code=429, detail="slow down")
        hits.append(now)
        _rl_hits[ip] = hits


class EvalStartRequest(BaseModel):
    awb: str = Field(min_length=4, max_length=40)
    tms_api_key: str = Field(min_length=8, max_length=200)


class EvalMessageRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


@router.post("/conversations")
def start_eval_conversation(body: EvalStartRequest, request: Request,
                            db: Session = Depends(get_db)):
    _require_eval_enabled()
    # generous limits: a judge replaying conversation turns quickly must never
    # be blocked; this only stops true flooding (hundreds of req/min).
    _rate_check(_client_ip(request), limit_per_min=120, burst=40)

    client = client_for_key(body.tms_api_key)
    # Validate the supplied credentials by reading the actual NDR from the TMS.
    try:
        ev = client.find_ndr_by_awb(body.awb.strip())
    except TmsAuthError:
        raise HTTPException(status_code=401, detail="invalid TMS API key")
    except TmsError as e:
        raise HTTPException(status_code=502,
                            detail=f"TMS error ({e.code}); retry shortly")
    if ev is None:
        raise HTTPException(status_code=404,
                            detail="AWB not found in the supplied tenant")

    tenant = get_or_create_judge_tenant(db, body.tms_api_key)
    log.info("eval start tenant=%s awb=%s kid=%s", tenant.id[:8],
             masking.mask_text_for_log(ev.get("awb", "")), client._kid)

    created = process_ndr_payload(db, tenant, ev)
    conv = db.execute(select(models.Conversation).where(
        models.Conversation.tenant_id == tenant.id,
        models.Conversation.awb == ev["awb"]).order_by(
        models.Conversation.created_at.desc())).scalars().first()
    if conv is None:
        raise HTTPException(status_code=500, detail="conversation could not be "
                                                    "created")
    msgs = db.execute(select(models.Message).where(
        models.Message.conversation_id == conv.id).order_by(
        models.Message.seq)).scalars().all()
    # contract: {"conversation_id": ..., "messages": [{"text": ...}]}
    return {"conversation_id": conv.id,
            "messages": [{"text": m.text} for m in msgs
                         if m.role in ("agent", "human_agent")]}


@router.post("/conversations/{conversation_id}/messages")
def eval_send_message(conversation_id: str, body: EvalMessageRequest,
                      request: Request, db: Session = Depends(get_db)):
    _require_eval_enabled()
    _rate_check(_client_ip(request), limit_per_min=240, burst=60)

    conv = db.get(models.Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="conversation not found")

    tenant = db.get(models.Tenant, conv.tenant_id)
    # synchronous processing: NLU, rules, and the TMS write-back all complete
    # before this response is returned.
    replies_out = orchestrator.handle_customer_message(db, tenant, conv.id,
                                                       body.text)
    return {"messages": [{"text": t} for t in replies_out]}


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"
