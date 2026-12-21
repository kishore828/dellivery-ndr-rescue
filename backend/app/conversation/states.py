"""Conversation state machine — states and allowed transitions."""
from __future__ import annotations

NEW = "NEW"
AWAITING_CUSTOMER = "AWAITING_CUSTOMER"          # contact sent, waiting for reply
COLLECTING_DETAILS = "COLLECTING_DETAILS"        # partial info collected
AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"  # summary shown, yes/no pending
ACTION_PENDING = "ACTION_PENDING"                # TMS write executing
RESOLVED = "RESOLVED"
ESCALATED = "ESCALATED"                          # no reply / handover to ops queue
HUMAN_TAKEOVER = "HUMAN_TAKEOVER"                # agent paused, human typing
REFUSED = "REFUSED"                              # refusal confirmed, RTO done
OPTED_OUT = "OPTED_OUT"                          # STOP honoured, never message again
CLOSED = "CLOSED"                                # closed politely / no action possible

ALL_STATES = [
    NEW, AWAITING_CUSTOMER, COLLECTING_DETAILS, AWAITING_CONFIRMATION,
    ACTION_PENDING, RESOLVED, ESCALATED, HUMAN_TAKEOVER, REFUSED, OPTED_OUT, CLOSED,
]

OPEN_STATES = {
    NEW, AWAITING_CUSTOMER, COLLECTING_DETAILS, AWAITING_CONFIRMATION, ACTION_PENDING,
}

# transitions the orchestrator may perform (guard rails, not exhaustive)
TRANSITIONS = {
    NEW: {AWAITING_CUSTOMER, ACTION_PENDING, OPTED_OUT, ESCALATED,
          HUMAN_TAKEOVER},
    AWAITING_CUSTOMER: {AWAITING_CUSTOMER, COLLECTING_DETAILS,
                        AWAITING_CONFIRMATION, ACTION_PENDING, RESOLVED,
                        ESCALATED, HUMAN_TAKEOVER, OPTED_OUT, CLOSED, REFUSED},
    COLLECTING_DETAILS: {COLLECTING_DETAILS, AWAITING_CONFIRMATION,
                         ACTION_PENDING, RESOLVED, ESCALATED, HUMAN_TAKEOVER,
                         OPTED_OUT, CLOSED, REFUSED},
    AWAITING_CONFIRMATION: {COLLECTING_DETAILS, AWAITING_CONFIRMATION,
                            ACTION_PENDING, RESOLVED, ESCALATED,
                            HUMAN_TAKEOVER, OPTED_OUT, CLOSED, REFUSED},
    ACTION_PENDING: {RESOLVED, REFUSED, COLLECTING_DETAILS, ESCALATED, OPTED_OUT,
                     HUMAN_TAKEOVER, CLOSED},
    HUMAN_TAKEOVER: {AWAITING_CUSTOMER, COLLECTING_DETAILS, AWAITING_CONFIRMATION,
                     RESOLVED, OPTED_OUT, CLOSED, REFUSED, HUMAN_TAKEOVER, ESCALATED},
    RESOLVED: {OPTED_OUT},
    ESCALATED: {OPTED_OUT, HUMAN_TAKEOVER},
    REFUSED: {OPTED_OUT},
    OPTED_OUT: set(),
    CLOSED: {OPTED_OUT},
}


def can_transition(src: str, dst: str) -> bool:
    if dst == OPTED_OUT:
        return True
    return dst in TRANSITIONS.get(src, set()) or src == dst
