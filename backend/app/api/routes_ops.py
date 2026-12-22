"""Operations console API: auth, overview, inbox, conversation detail,
takeover, manual messaging, analytics, brand configuration."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import models
from ..config import settings
from ..conversation import orchestrator
from ..db import get_db
from ..ops import analytics
from ..safety import masking
from ..services import get_or_create_default_tenant, get_or_create_eval_demo_tenant

router = APIRouter(prefix="/api/ops", tags=["ops"])

SESSION_TTL = 60 * 60 * 12
_revoked_sessions: set[str] = set()


def _sign_session(role: str) -> str:
    exp = int(time.time()) + SESSION_TTL
    nonce = secrets.token_urlsafe(16)
    payload = f"{role}.{exp}.{nonce}"
    sig = hmac.new(settings.app_secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def _verify_session_role(token: str | None) -> str | None:
    if not token or token in _revoked_sessions:
        return None
    parts = token.split(".")
    if len(parts) != 4:
        return None
    role, exp_s, nonce, sig = parts
    if role not in ("admin", "demo"):
        return None
    try:
        exp = int(exp_s)
    except ValueError:
        return None
    if exp < time.time():
        return None
    payload = f"{role}.{exp_s}.{nonce}"
    expected = hmac.new(settings.app_secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return role if hmac.compare_digest(sig, expected) else None


def _verify_session(token: str | None) -> bool:
    return _verify_session_role(token) is not None


def _client_hash(db: Session, conv: models.Conversation) -> str:
    shipment = db.get(models.Shipment, conv.shipment_id)
    return masking.mask_phone(shipment.customer_phone) if shipment else ""


def require_auth(request_session: str | None) -> str:
    role = _verify_session_role(request_session)
    if not role:
        raise HTTPException(status_code=401, detail="not authenticated")
    return role


def _ops_tenant(db: Session, role: str) -> models.Tenant:
    if role == "demo":
        return get_or_create_eval_demo_tenant(db)
    return get_or_create_default_tenant(db)


class LoginRequest(BaseModel):
    username: str = "admin"
    password: str


@router.post("/login")
def login(body: LoginRequest, response: Response):
    ok_user = hmac.compare_digest(body.username, settings.admin_user)
    ok_pass = hmac.compare_digest(body.password, settings.admin_password)
    if not (ok_user and ok_pass):
        raise HTTPException(status_code=401, detail="invalid credentials")
    token = _sign_session("admin")
    response.set_cookie("ops_session", token, httponly=True, samesite="lax",
                        max_age=SESSION_TTL)
    return {"ok": True, "role": "admin", "demo_mode": False}


@router.post("/demo-login")
def demo_login(response: Response):
    """Restricted evaluator demo session on isolated synthetic sandbox data."""
    token = _sign_session("demo")
    response.set_cookie("ops_session", token, httponly=True, samesite="lax",
                        max_age=SESSION_TTL)
    return {"ok": True, "role": "demo", "demo_mode": True}


@router.post("/logout")
def logout(response: Response, ops_session: str | None = Cookie(default=None)):
    if ops_session:
        _revoked_sessions.add(ops_session)
    response.delete_cookie("ops_session")
    return {"ok": True}


def auth_guard(ops_session: str | None = Cookie(default=None)) -> str:
    return require_auth(ops_session)


@router.get("/session")
def session_status(ops_session: str | None = Cookie(default=None)):
    role = _verify_session_role(ops_session)
    return {
        "authenticated": role is not None,
        "role": role,
        "demo_mode": role == "demo",
    }


@router.get("/overview")
def overview(ops_session: str | None = Cookie(default=None), db: Session = Depends(get_db)):
    role = auth_guard(ops_session)
    tenant = _ops_tenant(db, role)
    data = analytics.overview(db, tenant.id)
    data["demo_mode"] = role == "demo"
    data["definitions"] = {
        "total_ndrs": "distinct shipments with ingested NDR events (this tenant)",
        "total_conversations": "conversation threads opened in this tenant",
        "contacted_pct": "distinct contacted shipments / total_ndrs",
        "pending": "distinct shipments in NEW/AWAITING_CUSTOMER/COLLECTING_DETAILS/"
                   "AWAITING_CONFIRMATION/ACTION_PENDING",
        "rescued": "reattempt + address_update + prepaid (TMS-confirmed writes)",
        "rescued_pct": "rescued / total_conversations",
        "median_resolution_min": "median(resolved_at - created_at), resolved only",
        "estimated_savings_inr": "rescued*175 - (AI cost + 0.20/message)",
        "scheduled_vs_delivered": "sandbox shows scheduled outcomes; final "
                                  "delivery confirmation is not observable here",
    }
    return data


class ShipmentFilters(BaseModel):
    pass


@router.get("/shipments")
def list_shipments(ops_session: str | None = Cookie(default=None),
                   query: str = "",
                   status: str = "",
                   reason: str = "",
                   language: str = "",
                   brand: str = "",
                   date: str = "",
                   escalation_queue: int = 0,
                   page: int = 1,
                   per_page: int = 20,
                   db: Session = Depends(get_db)):
    role = auth_guard(ops_session)
    tenant = _ops_tenant(db, role)
    q = select(models.Conversation).where(
        models.Conversation.tenant_id == tenant.id)
    cq = [models.Conversation.tenant_id == tenant.id]
    if query:
        like = f"%{query.strip()}%"
        sub = select(models.Shipment.id).where(
            models.Shipment.awb.like(like))
        q = q.where(or_(models.Conversation.awb.like(like),
                        models.Conversation.shipment_id.in_(sub)))
    if status:
        q = q.where(models.Conversation.state == status)
    if reason:
        q = q.where(models.Conversation.reason_code == reason)
    if language:
        q = q.where(models.Conversation.language == language)
    if brand:
        q = q.where(models.Conversation.brand == brand)
    if date:
        q = q.where(func.date(models.Conversation.created_at) == date)
    if escalation_queue:
        q = q.where(or_(models.Conversation.state == "ESCALATED",
                        models.Conversation.human_takeover == True))  # noqa: E712
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.execute(q.order_by(models.Conversation.updated_at.desc())
                      .offset((page - 1) * per_page).limit(per_page)
                      ).scalars().all()
    out = []
    for conv in rows:
        shp = db.get(models.Shipment, conv.shipment_id)
        out.append({
            "conversation_id": conv.id,
            "awb": conv.awb,
            "awb_masked": "…" + conv.awb[-4:],
            "brand": conv.brand,
            "reason_code": conv.reason_code,
            "state": conv.state,
            "outcome": conv.outcome,
            "language": conv.language,
            "customer": masking.mask_name(shp.customer_name) if shp else "",
            "phone_masked": masking.mask_phone(shp.customer_phone) if shp else "",
            "city": shp.addr_city if shp else "",
            "next_attempt": (shp.next_attempt_date + " " + shp.next_attempt_slot)
            if shp and shp.next_attempt_date else "",
            "human_takeover": conv.human_takeover,
            "created_at": conv.created_at.isoformat() + "Z",
            "updated_at": conv.updated_at.isoformat() + "Z",
        })
    return {"total": total or 0, "page": page, "per_page": per_page,
            "items": out}


@router.get("/conversations/{conv_id}")
def conversation_detail(conv_id: str, ops_session: str | None = Cookie(default=None),
                        db: Session = Depends(get_db)):
    role = auth_guard(ops_session)
    conv = db.get(models.Conversation, conv_id)
    if conv is None:
        raise HTTPException(404, "conversation not found")
    tenant = _ops_tenant(db, role)
    if conv.tenant_id != tenant.id:
        raise HTTPException(403, "tenant isolation")   # tenant isolation
    shp = db.get(models.Shipment, conv.shipment_id)
    msgs = db.execute(select(models.Message).where(
        models.Message.conversation_id == conv.id)
        .order_by(models.Message.seq)).scalars().all()
    timeline = db.execute(select(models.TimelineEvent).where(
        models.TimelineEvent.conversation_id == conv.id)
        .order_by(models.TimelineEvent.seq, models.TimelineEvent.created_at)
        ).scalars().all()
    actions = db.execute(select(models.ActionExecution).where(
        models.ActionExecution.conversation_id == conv.id)).scalars().all()
    jobs = db.execute(select(models.ReminderJob).where(
        models.ReminderJob.conversation_id == conv.id)).scalars().all()
    return {
        "conversation_id": conv.id,
        "chat_token": conv.chat_token,
        "state": conv.state,
        "outcome": conv.outcome,
        "language": conv.language,
        "reason_code": conv.reason_code,
        "human_takeover": conv.human_takeover,
        "opted_out": conv.opted_out,
        "pending_action": conv.pending_action,
        "collected": conv.collected,
        "shipment": {
            "awb": conv.awb,
            "awb_masked": "…" + conv.awb[-4:],
            "brand": conv.brand,
            "status": shp.status if shp else "",
            "payment_mode": shp.payment_mode if shp else "",
            "cod_amount": shp.cod_amount if shp else 0,
            "customer_name_masked": masking.mask_name(shp.customer_name)
            if shp else "",
            "phone_masked": masking.mask_phone(shp.customer_phone) if shp else "",
            "address": {"line1": shp.addr_line1 if shp else "",
                        "city": shp.addr_city if shp else "",
                        "pincode": shp.addr_pincode if shp else ""},
            "next_attempt": {"date": shp.next_attempt_date if shp else "",
                             "slot": shp.next_attempt_slot if shp else ""},
            "payment_link": shp.payment_link if shp else "",
            "tms_synced_at": (shp.tms_status_synced_at.isoformat() + "Z")
            if shp and shp.tms_status_synced_at else None,
        },
        "messages": [{"id": m.id, "role": m.role, "text": m.text,
                      "created_at": m.created_at.isoformat() + "Z"} for m in msgs],
        "timeline": [{"id": t.id, "event": t.event, "detail": t.detail,
                      "created_at": t.created_at.isoformat() + "Z",
                      "data": t.data} for t in timeline],
        "actions": [{"id": a.id, "type": a.action_type, "status": a.status,
                     "attempts": a.attempts,
                     "key": a.idempotency_key[:8],
                     "payload_masked": masking.mask_payload_for_response(a.payload),
                     "last_error": a.last_error,
                     "created_at": a.created_at.isoformat() + "Z"}
                    for a in actions],
        "reminder_jobs": [{"kind": j.kind, "status": j.status,
                           "run_at": j.run_at.isoformat() + "Z"} for j in jobs],
    }


class ManualMessage(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


@router.post("/conversations/{conv_id}/takeover")
def takeover(conv_id: str, ops_session: str | None = Cookie(default=None),
             db: Session = Depends(get_db)):
    role = auth_guard(ops_session)
    tenant = _ops_tenant(db, role)
    conv = db.get(models.Conversation, conv_id)
    if conv is None or conv.tenant_id != tenant.id:
        raise HTTPException(403 if conv else 404, "tenant isolation" if conv else "not found")
    if not orchestrator.human_takeover(db, conv_id):
        raise HTTPException(400, "cannot take over")
    return {"ok": True}


@router.post("/conversations/{conv_id}/release")
def release(conv_id: str, ops_session: str | None = Cookie(default=None),
            db: Session = Depends(get_db)):
    role = auth_guard(ops_session)
    tenant = _ops_tenant(db, role)
    conv = db.get(models.Conversation, conv_id)
    if conv is None or conv.tenant_id != tenant.id:
        raise HTTPException(403 if conv else 404, "tenant isolation" if conv else "not found")
    if not orchestrator.release_to_agent(db, conv_id):
        raise HTTPException(400, "cannot release")
    return {"ok": True}


@router.post("/conversations/{conv_id}/manual")
def manual(conv_id: str, body: ManualMessage, ops_session: str | None = Cookie(default=None),
           db: Session = Depends(get_db)):
    role = auth_guard(ops_session)
    tenant = _ops_tenant(db, role)
    conv = db.get(models.Conversation, conv_id)
    if conv is None or conv.tenant_id != tenant.id:
        raise HTTPException(403 if conv else 404, "tenant isolation" if conv else "not found")
    ok = orchestrator.send_manual_message(db, tenant, conv_id, body.text)
    if not ok:
        raise HTTPException(400, "cannot send (opted out or unknown)")
    return {"ok": True}


@router.get("/analytics")
def analytics_view(ops_session: str | None = Cookie(default=None),
                   db: Session = Depends(get_db)):
    role = auth_guard(ops_session)
    tenant = _ops_tenant(db, role)
    return analytics.analytics(db, tenant.id)


class BrandUpdate(BaseModel):
    tone: str | None = None
    languages: str | None = None
    allowed_actions: str | None = None
    reminder_after_min: int | None = Field(default=None, ge=1, le=10080)
    escalate_after_min: int | None = Field(default=None, ge=1, le=10080)


@router.get("/brands")
def list_brands(ops_session: str | None = Cookie(default=None), db: Session = Depends(get_db)):
    role = auth_guard(ops_session)
    tenant = _ops_tenant(db, role)
    rows = db.execute(select(models.Brand).where(
        models.Brand.tenant_id == tenant.id).order_by(models.Brand.name)
        ).scalars().all()
    return {"demo_mode": role == "demo",
            "items": [{"id": b.id, "name": b.name, "tone": b.tone,
                       "languages": b.languages,
                       "allowed_actions": b.allowed_actions,
                       "reminder_after_min": b.reminder_after_min,
                       "escalate_after_min": b.escalate_after_min}
                      for b in rows]}


@router.put("/brands/{brand_id}")
def update_brand(brand_id: int, body: BrandUpdate,
                 ops_session: str | None = Cookie(default=None), db: Session = Depends(get_db)):
    role = auth_guard(ops_session)
    tenant = _ops_tenant(db, role)
    brand = db.get(models.Brand, brand_id)
    if brand is None or brand.tenant_id != tenant.id:
        raise HTTPException(404, "brand not found")
    for field in ("tone", "languages", "allowed_actions", "reminder_after_min",
                  "escalate_after_min"):
        val = getattr(body, field)
        if val is not None:
            setattr(brand, field, val)
    db.commit()
    return {"ok": True,
            "demo_mode": role == "demo",
            "brand": {"id": brand.id, "name": brand.name,
                      "tone": brand.tone,
                      "languages": brand.languages,
                      "allowed_actions": brand.allowed_actions,
                      "reminder_after_min": brand.reminder_after_min,
                      "escalate_after_min": brand.escalate_after_min}}
