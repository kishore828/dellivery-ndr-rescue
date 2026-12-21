"""Analytics: every dashboard metric computed from real database queries.

Metric definitions (with denominators) live in docs/metrics.md and are
surfaced through the API for the dashboard footer.
"""
from __future__ import annotations

import statistics

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import models
from ..config import settings
from ..conversation import states

RESCUED_OUTCOMES = ("reattempt", "address_update", "prepaid")


def overview(db: Session, tenant_id: str | None = None) -> dict:
    cq = [models.Conversation.tenant_id == tenant_id] if tenant_id else []
    sq = [models.Shipment.tenant_id == tenant_id] if tenant_id else []

    total_shipments = db.scalar(select(func.count(models.Shipment.id)).where(*sq))
    total_convs = db.scalar(select(func.count(models.Conversation.id)).where(*cq))
    contacted = db.scalar(select(func.count(func.distinct(models.Conversation.shipment_id))).where(
        *cq, models.Conversation.contact_sent_at.is_not(None)))
    pending = db.scalar(select(func.count(func.distinct(models.Conversation.shipment_id))).where(
        *cq, models.Conversation.state.in_(list(states.OPEN_STATES))))
    resolved = db.scalar(select(func.count(func.distinct(models.Conversation.shipment_id))).where(
        *cq, models.Conversation.state.in_([states.RESOLVED, states.REFUSED,
                                            states.CLOSED])))
    escalated = db.scalar(select(func.count(func.distinct(models.Conversation.shipment_id))).where(
        *cq, models.Conversation.state == states.ESCALATED))
    human_takeover = db.scalar(select(func.count(func.distinct(models.Conversation.shipment_id))).where(
        *cq, models.Conversation.human_takeover == True))  # noqa: E712

    outcome_rows = db.execute(
        select(models.Conversation.outcome, func.count(models.Conversation.id))
        .where(*cq, models.Conversation.outcome != "")
        .group_by(models.Conversation.outcome)).all()
    outcomes = {k: v for k, v in outcome_rows}
    opted_out = outcomes.get("opt_out", 0)
    rescued = sum(outcomes.get(k, 0) for k in RESCUED_OUTCOMES)
    rto = outcomes.get("rto", 0)

    rows = db.execute(
        select(models.Conversation.created_at, models.Conversation.resolved_at)
        .where(*cq, models.Conversation.resolved_at.is_not(None))).all()
    minutes = [(r.resolved_at - r.created_at).total_seconds() / 60.0
               for r in rows if r.resolved_at and r.resolved_at >= r.created_at]
    median_min = statistics.median(minutes) if minutes else None
    avg_min = statistics.mean(minutes) if minutes else None

    ai_row = db.execute(
        select(func.coalesce(func.sum(models.AiUsage.cost_usd), 0.0),
               func.count(models.AiUsage.id))).first()
    ai_cost_usd = float(ai_row[0] or 0)
    ai_calls = int(ai_row[1] or 0)

    msgs = db.scalar(
        select(func.count(models.Message.id))
        .select_from(models.Message)
        .join(models.Conversation,
              models.Conversation.id == models.Message.conversation_id)
        .where(models.Message.role.in_(["agent", "human_agent"]), *cq))

    msg_cost_inr = (msgs or 0) * settings.msg_cost_inr
    usd_inr = settings.usd_inr
    total_cost_inr = ai_cost_usd * usd_inr + msg_cost_inr
    cost_per_rescued = (total_cost_inr / rescued) if rescued else None
    est_savings_inr = rescued * settings.rto_cost_inr - total_cost_inr

    return {
        "total_ndrs": total_shipments or 0,
        "total_conversations": total_convs or 0,
        "contacted": contacted or 0,
        "contacted_pct": (round(100.0 * (contacted or 0) / total_shipments, 1)
                          if total_shipments else 0.0),
        "pending": pending or 0,
        "resolved": resolved or 0,
        "re_attempts_scheduled": outcomes.get("reattempt", 0),
        "address_corrections": outcomes.get("address_update", 0),
        "prepaid_switches": outcomes.get("prepaid", 0),
        "refusals_rto": rto,
        "opt_outs": opted_out,
        "no_reply": outcomes.get("no_reply", 0),
        "closed_politely": outcomes.get("close_politely", 0),
        "redirects": outcomes.get("redirect", 0),
        "no_promise": outcomes.get("no_promise", 0),
        "human_escalations": escalated or 0,
        "human_takeovers": human_takeover or 0,
        "rescued": rescued,
        "rescued_pct": (round(100.0 * rescued / total_convs, 1)
                        if total_convs else 0.0),
        "escalation_rate_pct": (round(100.0 * (escalated or 0) / total_convs, 1)
                                if total_convs else 0.0),
        "median_resolution_min": round(median_min, 1) if median_min else None,
        "avg_resolution_min": round(avg_min, 1) if avg_min else None,
        "estimated_savings_inr": round(est_savings_inr, 2) if rescued else 0,
        "estimated_cost_per_rescued_inr": (round(cost_per_rescued, 2)
                                           if cost_per_rescued else None),
        "ai_cost_usd": round(ai_cost_usd, 4),
        "ai_calls": ai_calls,
        "llm_provider": settings.llm_provider,
        "llm_model": settings.llm_model,
        "messages_sent": msgs or 0,
    }


def analytics(db: Session, tenant_id: str | None = None) -> dict:
    cq = [models.Conversation.tenant_id == tenant_id] if tenant_id else []
    base = overview(db, tenant_id)

    by_reason = db.execute(
        select(models.Conversation.reason_code, models.Conversation.outcome,
               func.count(models.Conversation.id))
        .where(*cq).group_by(models.Conversation.reason_code,
                             models.Conversation.outcome)).all()
    reason_map: dict[str, dict] = {}
    for reason, outcome, n in by_reason:
        reason_map.setdefault(reason or "", {})[outcome or "none"] = n

    by_language = db.execute(
        select(models.Conversation.language, models.Conversation.outcome,
               func.count(models.Conversation.id))
        .where(*cq).group_by(models.Conversation.language,
                             models.Conversation.outcome)).all()
    lang_map: dict[str, dict] = {}
    for lang, outcome, n in by_language:
        lang_map.setdefault(lang or "en", {})[outcome or "none"] = n

    trend_rows = db.execute(
        select(models.Conversation.created_at, models.Conversation.resolved_at,
               models.Conversation.outcome).where(*cq)).all()
    trend: dict[str, dict] = {}
    for created, resolved_at, outcome in trend_rows:
        day = created.strftime("%Y-%m-%d")
        d = trend.setdefault(day, {"opened": 0, "resolved": 0, "rescued": 0})
        d["opened"] += 1
        if resolved_at:
            d["resolved"] += 1
            if outcome in RESCUED_OUTCOMES:
                d["rescued"] += 1

    response_rows = db.execute(
        select(models.Conversation.contact_sent_at,
               models.Conversation.last_customer_at).where(*cq)).all()
    replied = sum(1 for _c, last_c in response_rows if last_c is not None)
    response_rate = (round(100.0 * replied / len(response_rows), 1)
                     if response_rows else 0.0)

    return {
        "overview": base,
        "by_reason": reason_map,
        "by_language": lang_map,
        "trend": dict(sorted(trend.items())),
        "response_rate_pct": response_rate,
        "metric_definitions": {
            "total_ndrs": "shipments with an ingested NDR event (tenant-scoped)",
            "contacted": "conversations with a first contact message sent",
            "pending": "state in NEW/AWAITING_CUSTOMER/COLLECTING_DETAILS/"
                       "AWAITING_CONFIRMATION/ACTION_PENDING",
            "rescued": "reattempt + address_update + prepaid outcomes",
            "rescued_pct": "rescued / total conversations",
            "median_resolution_min": "median(resolved_at - created_at) over "
                                     "conversations with resolved_at",
            "estimated_savings_inr": "rescued * RTO_COST_INR - (AI + messaging) "
                                     "cost",
            "note": "'scheduled' outcomes are TMS-confirmed writes, not final "
                    "delivery confirmations; the sandbox cannot observe delivery",
        },
    }
