"""Service layer: tenants, TMS client registry, seeding."""
from __future__ import annotations

import base64
import hashlib
import logging
import os
import threading

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .config import settings
from .tms.client import TmsClient, TmsError

log = logging.getLogger("svc.tenants")

_fernet_lock = threading.Lock()
_fernet: Fernet | None = None


def _get_fernet() -> Fernet | None:
    global _fernet
    with _fernet_lock:
        if _fernet is None:
            secret = settings.app_secret
            if not secret:
                return None
            digest = hashlib.sha256(secret.encode()).digest()
            _fernet = Fernet(base64.urlsafe_b64encode(digest))
        return _fernet


def encrypt_key(api_key: str) -> str:
    f = _get_fernet()
    if not f:
        return ""
    return f.encrypt(api_key.encode()).decode()


def decrypt_key(enc: str) -> str:
    f = _get_fernet()
    if not f or not enc:
        return ""
    try:
        return f.decrypt(enc.encode()).decode()
    except InvalidToken:
        log.error("key decryption failed (APP_SECRET changed?)")
        return ""


def key_hash(api_key: str) -> str:
    return hashlib.sha256(("k:" + api_key).encode()).hexdigest()[:32]


# --------------------------------------------------------------- client cache

_clients: dict[str, TmsClient] = {}
_clients_lock = threading.Lock()


def client_for_key(api_key: str) -> TmsClient:
    """One TmsClient per key per process; shares the per-key rate limiter."""
    with _clients_lock:
        c = _clients.get(api_key)
        if c is None:
            c = TmsClient(api_key)
            _clients[api_key] = c
        return c


def get_tenant_client(db: Session, tenant: models.Tenant) -> TmsClient | None:
    key = tenant_api_key(db, tenant)
    if not key:
        return None
    return client_for_key(key)


def tenant_api_key(db: Session, tenant: models.Tenant) -> str:
    enc = tenant.tms_api_key_enc
    if enc:
        return decrypt_key(enc)
    # in-memory cache for tenants created this process (key not re-encrypted)
    cached = _inmem_keys.get(tenant.id)
    return cached or ""


_inmem_keys: dict[str, str] = {}


# ------------------------------------------------------------------- tenants

def get_or_create_default_tenant(db: Session) -> models.Tenant:
    """The pilot's own tenant; self-provisions a sandbox key when needed."""
    t = db.execute(select(models.Tenant).where(models.Tenant.is_judge == False)).scalars().first()
    if t:
        return t
    t = models.Tenant(id=models.new_id("tnt"), name=settings.tms_tenant_name)
    db.add(t)
    db.flush()
    _provision_key(db, t)
    seed_brands(db, t)
    db.commit()
    return t


def _provision_key(db: Session, tenant: models.Tenant) -> bool:
    """Create or attach the TMS key for a tenant. Returns True on success."""
    if settings.tms_api_key:
        tenant.tms_api_key_enc = encrypt_key(settings.tms_api_key)
        tenant.tms_key_hash = key_hash(settings.tms_api_key)
        _inmem_keys[tenant.id] = settings.tms_api_key
        return True
    try:
        resp = TmsClient.create_tenant(f"{settings.tms_tenant_name}-{tenant.id[:8]}")
        api_key = resp.get("api_key", "")
        if api_key:
            tenant.tms_api_key_enc = encrypt_key(api_key)
            tenant.tms_key_hash = key_hash(api_key)
            _inmem_keys[tenant.id] = api_key
            log.info("provisioned sandbox tenant name=%s ndrs=%s",
                     resp.get("tenant_id"), resp.get("ndr_events"))
            return True
    except Exception as e:
        log.error("tenant provisioning failed: %s", type(e).__name__)
    return False


def get_or_create_judge_tenant(db: Session, tms_api_key: str) -> models.Tenant:
    """Isolated tenant per judge-supplied key (matched by key hash)."""
    kh = key_hash(tms_api_key)
    t = db.execute(select(models.Tenant).where(models.Tenant.tms_key_hash == kh)
                   ).scalar_one_or_none()
    if t:
        _inmem_keys[t.id] = tms_api_key
        return t
    t = models.Tenant(id=models.new_id("tnt"), name="judge",
                      is_judge=True, tms_key_hash=kh)
    t.tms_api_key_enc = encrypt_key(tms_api_key)
    db.add(t)
    db.flush()
    seed_brands(db, t)
    db.commit()
    return t


def seed_brands(db: Session, tenant: models.Tenant):
    existing = db.execute(select(models.Brand).where(models.Brand.tenant_id == tenant.id)
                          ).scalars().first()
    if existing:
        return
    for name in ["The Souled Store", "Bombay Shaving Co", "boAt", "Lenskart Lite",
                 "Sugar Cosmetics", "Snitch", "Wakefit", "Bewakoof", "Plum", "Mamaearth"]:
        db.add(models.Brand(tenant_id=tenant.id, name=name))
    db.flush()


def get_or_create_eval_demo_tenant(db: Session) -> models.Tenant:
    """Isolated synthetic sandbox tenant for evaluator 'Explore Demo Dashboard'.

    Never holds a real TMS API key, never touches the production default tenant
    or judge tenants, and uses synthetic masked sandbox shipments only.
    """
    t = db.execute(
        select(models.Tenant).where(models.Tenant.tms_key_hash == "eval_demo_sandbox")
    ).scalar_one_or_none()
    if t is None:
        t = models.Tenant(
            id="tnt_eval_demo",
            name="eval-demo-sandbox",
            is_judge=True,
            tms_key_hash="eval_demo_sandbox",
            tms_api_key_enc="",
        )
        db.add(t)
        db.flush()
    seed_brands(db, t)
    _seed_eval_demo_data(db, t)
    db.commit()
    return t


def _seed_eval_demo_data(db: Session, tenant: models.Tenant) -> None:
    """Populate realistic synthetic NDR shipments/conversations once for demo."""
    existing = db.execute(
        select(models.Shipment.id).where(models.Shipment.tenant_id == tenant.id)
    ).scalars().first()
    if existing:
        return

    from datetime import timedelta
    from .tms.actions import idempotency_key_for

    now = models.utcnow()
    samples = [
        ("AWBDEMO0001", "Wakefit", "CUSTOMER_NOT_REACHABLE", "en", "AWAITING_CUSTOMER", "",
         "Aarav Sharma", "9000000001", "Bengaluru", "560038", "NDR", "COD", 1499.0, False, False),
        ("AWBDEMO0002", "boAt", "ADDRESS_ISSUE", "hi", "RESOLVED", "address_update",
         "Priya Verma", "9000000002", "New Delhi", "110016", "ADDRESS_UPDATED", "COD", 899.0, False, False),
        ("AWBDEMO0003", "Lenskart Lite", "COD_NOT_READY", "ta", "RESOLVED", "prepaid",
         "Karthik Raja", "9000000003", "Chennai", "600001", "PREPAID_PENDING", "PREPAID_PENDING", 1299.0, False, False),
        ("AWBDEMO0004", "Snitch", "FUTURE_DELIVERY_REQUESTED", "hinglish", "AWAITING_CONFIRMATION", "",
         "Rohan Mehta", "9000000004", "Mumbai", "400013", "NDR", "COD", 1699.0, False, False),
        ("AWBDEMO0005", "Plum", "CUSTOMER_NOT_REACHABLE", "en", "HUMAN_TAKEOVER", "",
         "Neha Kapoor", "9000000005", "Pune", "411001", "NDR", "COD", 649.0, True, False),
        ("AWBDEMO0006", "Sugar Cosmetics", "CUSTOMER_REFUSED", "hinglish", "REFUSED", "rto",
         "Ananya Gupta", "9000000006", "Jaipur", "302001", "RTO_CONFIRMED", "COD", 799.0, False, False),
        ("AWBDEMO0007", "The Souled Store", "CUSTOMER_NOT_REACHABLE", "en", "ESCALATED", "no_reply",
         "Vikram Joshi", "9000000007", "Hyderabad", "500081", "NDR", "COD", 999.0, False, False),
        ("AWBDEMO0008", "Bewakoof", "FUTURE_DELIVERY_REQUESTED", "ta", "OPTED_OUT", "opt_out",
         "Divya Sundar", "9000000008", "Coimbatore", "641002", "OPTED_OUT", "COD", 549.0, False, True),
        ("AWBDEMO0009", "Mamaearth", "ADDRESS_ISSUE", "hi", "COLLECTING_DETAILS", "",
         "Suresh Yadav", "9000000009", "Lucknow", "226001", "NDR", "COD", 449.0, False, False),
        ("AWBDEMO0010", "Bombay Shaving Co", "COD_NOT_READY", "en", "RESOLVED", "reattempt",
         "Kabir Malhotra", "9000000010", "Gurugram", "122001", "REATTEMPT_SCHEDULED", "COD", 1199.0, False, False),
    ]

    for idx, (awb, brand, reason, lang, state, outcome, cname, cphone,
              city, pin, shp_status, pay_mode, cod, takeover, opted) in enumerate(samples, start=1):
        created = now - timedelta(minutes=180 - idx * 12)
        resolved_at = (created + timedelta(minutes=14)) if outcome in ("reattempt", "address_update", "prepaid", "rto") else None
        shp = models.Shipment(
            id=f"shp_demo_{idx:02d}",
            tenant_id=tenant.id,
            awb=awb,
            brand=brand,
            status=shp_status,
            payment_mode=pay_mode,
            cod_amount=cod,
            customer_name=cname,
            customer_phone=cphone,
            preferred_language=lang,
            addr_line1=f"Plot {10 + idx}, Demo Street",
            addr_landmark="Near Metro Pillar",
            addr_city=city,
            addr_pincode=pin,
            next_attempt_date="2026-12-23" if outcome == "reattempt" else "",
            next_attempt_slot="evening" if outcome == "reattempt" else "",
            payment_link="https://pay.sandbox.dellivery.example/demo" if pay_mode == "PREPAID_PENDING" else "",
            opted_out=opted,
        )
        db.add(shp)
        db.flush()

        conv = models.Conversation(
            id=f"cnv_demo_{idx:02d}",
            tenant_id=tenant.id,
            shipment_id=shp.id,
            awb=awb,
            brand=brand,
            reason_code=reason,
            state=state,
            language=lang,
            outcome=outcome,
            human_takeover=takeover,
            opted_out=opted,
            chat_token=f"tok_demo_{idx:02d}",
            contact_sent_at=created + timedelta(minutes=1),
            last_customer_at=created + timedelta(minutes=4) if state != "ESCALATED" else None,
            last_agent_at=created + timedelta(minutes=5),
            resolved_at=resolved_at,
            created_at=created,
            updated_at=created + timedelta(minutes=15),
        )
        db.add(conv)
        db.flush()

        db.add(models.NdrEvent(
            tenant_id=tenant.id,
            ndr_id=f"ndr_demo_{idx:02d}",
            awb=awb,
            reason_code=reason,
            courier_remark="Synthetic demo NDR event",
            attempt_no=1,
            attempted_at=created.isoformat() + "Z",
        ))
        db.add_all([
            models.Message(
                conversation_id=conv.id, seq=1, role="agent", language=lang,
                text=f"Hello! This is {brand} delivery support regarding synthetic demo order {awb}.",
                created_at=created + timedelta(minutes=1),
            ),
            models.TimelineEvent(
                tenant_id=tenant.id, shipment_id=shp.id, conversation_id=conv.id, seq=1,
                event="NDR_RECEIVED", detail=f"reason={reason} brand={brand}",
                created_at=created,
            ),
            models.TimelineEvent(
                tenant_id=tenant.id, shipment_id=shp.id, conversation_id=conv.id, seq=2,
                event="OUTREACH_SENT", detail=f"lang={lang}",
                created_at=created + timedelta(minutes=1),
            ),
        ])
        if state != "ESCALATED":
            db.add(models.Message(
                conversation_id=conv.id, seq=2, role="customer", language=lang,
                text="Please reschedule to tomorrow evening." if lang == "en" else f"Synthetic {lang} customer reply.",
                created_at=created + timedelta(minutes=4),
            ))
        if outcome in ("reattempt", "address_update", "prepaid", "rto"):
            act_type = "address" if outcome == "address_update" else outcome
            payload = {"awb": awb, "demo": True}
            db.add(models.ActionExecution(
                id=f"act_demo_{idx:02d}",
                tenant_id=tenant.id,
                conversation_id=conv.id,
                shipment_id=shp.id,
                awb=awb,
                action_type=act_type,
                payload=payload,
                idempotency_key=idempotency_key_for(tenant.id, awb, act_type, payload),
                status="succeeded",
                attempts=1,
                confirmed_at=resolved_at,
                created_at=created + timedelta(minutes=10),
            ))
            db.add(models.TimelineEvent(
                tenant_id=tenant.id, shipment_id=shp.id, conversation_id=conv.id, seq=3,
                event="TMS_ACTION_SUCCEEDED", detail=f"action={act_type} synthetic demo write",
                created_at=resolved_at,
            ))
        if state == "AWAITING_CUSTOMER":
            db.add(models.ReminderJob(
                conversation_id=conv.id, tenant_id=tenant.id, kind="reminder",
                run_at=created + timedelta(minutes=60), status="pending",
            ))


def ensure_demo_tenant() -> models.Tenant | None:
    """Startup helper: make sure the default tenant exists with a usable key."""
    from .db import session_scope
    with session_scope() as db:
        try:
            t = get_or_create_default_tenant(db)
            if not tenant_api_key(db, t):
                if _provision_key(db, t):
                    db.commit()
            return t
        except TmsError as e:
            log.error("demo tenant bootstrap deferred: %s", type(e).__name__)
            return None
