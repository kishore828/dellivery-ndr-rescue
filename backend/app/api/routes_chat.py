"""Customer chat API (mobile web) + demo flow."""
from __future__ import annotations

import threading

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models
from ..conversation import orchestrator
from ..db import get_db
from ..services import get_or_create_default_tenant

router = APIRouter(prefix="/api/chat", tags=["chat"])

_send_locks: dict[str, threading.Lock] = {}


def _conv_by_token(db: Session, token: str) -> models.Conversation:
    conv = db.execute(select(models.Conversation).where(
        models.Conversation.chat_token == token)).scalar_one_or_none()
    if conv is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    return conv


class DemoStartRequest(BaseModel):
    reason_code: str = Field(default="CUSTOMER_NOT_REACHABLE")
    language: str = Field(default="en")


class MessageRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


def _conv_payload(db: Session, conv: models.Conversation) -> dict:
    shipment = db.get(models.Shipment, conv.shipment_id)
    msgs = db.execute(select(models.Message).where(
        models.Message.conversation_id == conv.id)
        .order_by(models.Message.seq)).scalars().all()
    return {
        "conversation_id": conv.id,
        "token": conv.chat_token,   # public token used by chat endpoints
        "state": conv.state,
        "language": conv.language,
        "brand": conv.brand,
        "awb_masked": "…" + conv.awb[-4:],
        "reason_code": conv.reason_code,
        "opted_out": conv.opted_out,
        "human_takeover": conv.human_takeover,
        "cod_amount": shipment.cod_amount if shipment else 0,
        "payment_link": shipment.payment_link if shipment else "",
        "messages": [{"id": m.id, "role": m.role, "text": m.text,
                      "created_at": m.created_at.isoformat() + "Z",
                      "meta": m.meta} for m in msgs],
    }


@router.post("/demo")
def start_demo(body: DemoStartRequest, db: Session = Depends(get_db)):
    """Sandbox demo flow: create a fresh NDR through the TMS and open the chat."""
    tenant = get_or_create_default_tenant(db)
    from ..services import get_tenant_client
    client = get_tenant_client(db, tenant)
    if client is None:
        raise HTTPException(status_code=503, detail="TMS not connected yet; "
                                                    "try again in a minute")
    if body.reason_code not in {"CUSTOMER_NOT_REACHABLE", "ADDRESS_ISSUE",
                                "FUTURE_DELIVERY_REQUESTED", "CUSTOMER_REFUSED",
                                "COD_NOT_READY"}:
        raise HTTPException(status_code=400, detail="unknown reason_code")
    lang = body.language if body.language in {"en", "hi", "ta", "hinglish"} else "en"
    try:
        ev = client.request("POST", "/v1/sandbox/ndr",
                            {"reason_code": body.reason_code, "language": lang,
                             "customer_name": "Demo Customer"}).data
    except Exception:
        raise HTTPException(status_code=502, detail="TMS sandbox failed to create "
                                                    "a demo NDR; try again")
    from ..ingest.poller import process_ndr_payload
    process_ndr_payload(db, tenant, ev)
    conv = db.execute(select(models.Conversation).where(
        models.Conversation.tenant_id == tenant.id,
        models.Conversation.awb == ev["awb"]).order_by(
        models.Conversation.created_at.desc())).scalars().first()
    if conv is None:
        raise HTTPException(status_code=500, detail="conversation missing")
    return _conv_payload(db, conv)


@router.get("/{token}")
def get_conversation(token: str, db: Session = Depends(get_db)):
    conv = _conv_by_token(db, token)
    return _conv_payload(db, conv)


@router.get("/{token}/messages")
def poll_messages(token: str, since: int = 0,
                  db: Session = Depends(get_db)):
    """Reliable polling endpoint for the mobile chat UI."""
    conv = _conv_by_token(db, token)
    msgs = db.execute(select(models.Message).where(
        models.Message.conversation_id == conv.id,
        models.Message.id > since).order_by(models.Message.seq)).scalars().all()
    return {"state": conv.state, "language": conv.language,
            "human_takeover": conv.human_takeover,
            "opted_out": conv.opted_out,
            "messages": [{"id": m.id, "role": m.role, "text": m.text,
                          "created_at": m.created_at.isoformat() + "Z",
                          "meta": m.meta} for m in msgs]}


@router.post("/{token}/messages")
def send_message(token: str, body: MessageRequest,
                 request: Request, db: Session = Depends(get_db)):
    conv = _conv_by_token(db, token)
    tenant = db.get(models.Tenant, conv.tenant_id)
    replies_out = orchestrator.handle_customer_message(db, tenant, conv.id,
                                                       body.text)
    return {"messages": [{"text": t} for t in replies_out]}
