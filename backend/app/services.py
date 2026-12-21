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
