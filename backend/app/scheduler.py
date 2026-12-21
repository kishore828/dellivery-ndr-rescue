"""Background scheduler: NDR polling, reminder/escalation jobs, webhook reg.

Runs inside the FastAPI process as an asyncio task; all state is DB-backed so
restarts never lose conversations, pending actions or reminders.
"""
from __future__ import annotations

import asyncio
import logging

from sqlalchemy import select

from . import models
from .config import settings
from .conversation import orchestrator
from .db import session_scope
from .ingest.poller import poll_tenant
from .services import ensure_demo_tenant, get_tenant_client
from .tms.client import TmsError

log = logging.getLogger("scheduler")


async def _poll_loop():
    interval = max(int(settings.poll_interval_sec), 20)
    while True:
        try:
            await asyncio.to_thread(_poll_once)
        except Exception:
            log.exception("poll loop iteration failed")
        await asyncio.sleep(interval)


def _poll_once():
    with session_scope() as db:
        tenant = ensure_demo_tenant_row(db)
        if tenant is None:
            return
        client = get_tenant_client(db, tenant)
        if client is None:
            return
        try:
            poll_tenant(db, tenant, client)
        except TmsError as e:
            log.warning("poll error code=%s", e.code)


def ensure_demo_tenant_row(db):
    from .services import get_or_create_default_tenant
    try:
        return get_or_create_default_tenant(db)
    except Exception:
        return None


async def _jobs_loop():
    while True:
        try:
            await asyncio.to_thread(_jobs_once)
        except Exception:
            log.exception("jobs loop iteration failed")
        await asyncio.sleep(20)


def _jobs_once():
    with session_scope() as db:
        tenant = ensure_demo_tenant_row(db)
        if tenant is None:
            return
        client = get_tenant_client(db, tenant)
        orchestrator.process_due_jobs(db, client)
        if client is not None:
            from .tms.actions import reconcile_pending_actions
            reconcile_pending_actions(db, tenant.id, client)


async def _startup_init():
    # give the API a moment to bind, then bootstrap the tenant + first poll
    await asyncio.sleep(0.5)
    try:
        await asyncio.to_thread(_bootstrap_once)
    except Exception:
        log.exception("bootstrap failed (will retry on next loop)")


def _bootstrap_once():
    with session_scope() as db:
        tenant = ensure_demo_tenant_row(db)
        if tenant is None:
            return
        client = get_tenant_client(db, tenant)
        if client is None:
            log.warning("no TMS key yet; poller will retry")
            return
        if settings.public_base_url and tenant.id:
            cursor = db.get(models.PollCursor, tenant.id)
            if cursor is None or not cursor.webhook_registered:
                try:
                    client.register_webhook(
                        settings.public_base_url.rstrip("/") + "/api/webhooks/tms")
                    cursor = cursor or models.PollCursor(id=tenant.id)
                    cursor.webhook_registered = True
                    db.add(cursor)
                    log.info("webhook registered")
                except TmsError as e:
                    log.warning("webhook registration failed code=%s", e.code)
        poll_tenant(db, tenant, client)


def start_background_tasks(app):
    async def runner():
        await _startup_init()
        await asyncio.gather(_poll_loop(), _jobs_loop())
    task = asyncio.get_event_loop().create_task(runner())
    return task
