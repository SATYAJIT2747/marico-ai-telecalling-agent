"""Non-order call outcomes: callbacks, escalations, complaints, DNC, market insights,
and the episodic call note written at the end of every call."""
from datetime import datetime

from .. import db

OUTCOMES = {
    "ORDER_PLACED", "CALLBACK", "NO_ORDER", "ESCALATED", "COMPLAINT_LOGGED",
    "DO_NOT_CALL", "WRONG_PERSON", "NO_ANSWER",
}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _retailer(call_id: str) -> str:
    return db.row("SELECT retailer_id FROM calls WHERE call_id = ?", (call_id,))["retailer_id"]


def schedule_callback(call_id: str, requested_time: str, reason: str) -> dict:
    rid = _retailer(call_id)
    cid = db.execute(
        "INSERT INTO callbacks(call_id, retailer_id, requested_time, reason, created_at) VALUES(?,?,?,?,?)",
        (call_id, rid, requested_time, reason, _now()),
    )
    return {"ok": True, "callback_id": cid, "requested_time": requested_time,
            "instruction": "Confirm the time briefly, say goodbye, and call end_call(CALLBACK)."}


def escalate(call_id: str, category: str, details: str) -> dict:
    rid = _retailer(call_id)
    eid = db.execute(
        "INSERT INTO escalations(call_id, retailer_id, category, details, created_at) VALUES(?,?,?,?,?)",
        (call_id, rid, category.upper(), details, _now()),
    )
    return {"ok": True, "ticket_id": f"ESC-{eid:05d}", "category": category.upper()}


def mark_dnc(call_id: str, reason: str) -> dict:
    rid = _retailer(call_id)
    db.execute("UPDATE retailer_preferences SET Do_Not_Call_Flag = 'Yes' WHERE Retailer_ID = ?", (rid,))
    db.execute("UPDATE call_queue SET status = 'CANCELLED_DNC' WHERE retailer_id = ? AND status = 'PENDING'",
               (rid,))
    escalate(call_id, "DO_NOT_CALL", reason)
    return {"ok": True, "retailer_id": rid, "do_not_call": True}


def log_insight(call_id: str, insight: str) -> dict:
    rid = _retailer(call_id)
    db.execute("INSERT INTO market_insights(call_id, retailer_id, insight, created_at) VALUES(?,?,?,?)",
               (call_id, rid, insight, _now()))
    return {"ok": True}


def end_call(call_id: str, outcome: str, summary: str) -> dict:
    outcome = outcome.upper().strip()
    if outcome not in OUTCOMES:
        return {"ok": False, "error": f"outcome must be one of {sorted(OUTCOMES)}"}
    if db.row("SELECT 1 FROM calls WHERE call_id = ? AND ended_at IS NOT NULL", (call_id,)):
        return {"ok": True, "already_closed": True,
                "instruction": "Call already closed. Just say a brief goodbye."}
    has_order = db.row("SELECT order_id FROM orders WHERE call_id = ?", (call_id,))
    if outcome == "ORDER_PLACED" and not has_order:
        return {"ok": False, "error": "No order was placed on this call; choose another outcome."}
    if has_order:
        outcome = "ORDER_PLACED"
    rid = _retailer(call_id)
    db.execute("UPDATE calls SET ended_at = ?, outcome = ?, summary = ? WHERE call_id = ?",
               (_now(), outcome, summary, call_id))
    # Episodic memory: the next call to this retailer will see this note.
    if outcome != "WRONG_PERSON":
        db.execute("INSERT INTO call_notes(call_id, retailer_id, created_at, outcome, note) VALUES(?,?,?,?,?)",
                   (call_id, rid, _now(), outcome, summary))
    return {"ok": True, "outcome": outcome,
            "instruction": "Call is closed. Say a brief, polite goodbye in the retailer's language."}
