"""Daily call planner: decides WHO to call, WHEN, and WHY. Deterministic code, no LLM.

    python -m app.planner            # build today's queue and print it

Priority score (0..1) per retailer:
    0.50 * urgency   - how overdue the most-due SKU is (due_ratio, capped at 2x cycle)
    0.30 * value     - typical order value vs the biggest outlet (bigger outlets first)
    0.20 * follow-up - an open callback request scores 1.0, an open complaint 0.5
Hard rules (never overridden by the score):
    * Do-Not-Call retailers are never queued
    * nothing due (urgency < 0.7 cycle) and no follow-up -> not called today (saves cost)
    * a retailer called in the last 2 days is skipped unless they asked for a callback
Each queued call gets a slot = the retailer's preferred calling window.
At scale (5 lakh/day) the same scoring runs as a nightly batch job and the slots feed a
time-bucketed queue (see docs/architecture.md).
"""
from datetime import datetime, timedelta

from . import db
from .config import DATA_AS_OF
from .services import recommend, retailers

DUE_MIN = 0.7
COOLDOWN_DAYS = 2


def score(retailer_id: str) -> dict | None:
    prof = retailers.profile(retailer_id)
    if not prof or retailers.is_dnc(retailer_id):
        return None
    sugg = recommend.reorder_suggestions(retailer_id)
    top = max((s["due_ratio"] for s in sugg), default=0)
    callback = db.row("SELECT requested_time FROM callbacks WHERE retailer_id = ? AND status = 'OPEN' "
                      "ORDER BY id DESC LIMIT 1", (retailer_id,))
    complaint = db.row("SELECT 1 FROM escalations WHERE retailer_id = ? AND status = 'OPEN' "
                       "AND category = 'COMPLAINT'", (retailer_id,))
    follow = 1.0 if callback else 0.5 if complaint else 0.0
    if top < DUE_MIN and not follow:
        return None
    recent = db.row("SELECT 1 FROM calls WHERE retailer_id = ? AND started_at >= ?",
                    (retailer_id, (datetime.now() - timedelta(days=COOLDOWN_DAYS)).isoformat()))
    if recent and not callback:
        return None
    due = [s for s in sugg if s["due"]]
    reason = (f"callback requested ({callback['requested_time']})" if callback else
              "open complaint follow-up" if complaint else
              f"{len(due)} SKU(s) due, most overdue {top:.1f}x cycle: " + ", ".join(s["name"] for s in due[:2]))
    return {"retailer_id": retailer_id, "name": prof["Retailer_Name"], "urgency": min(top, 2) / 2,
            "value": prof["typical_order_value"] or 0, "follow": follow,
            "slot": callback["requested_time"] if callback else prof["Preferred_Calling_Window"],
            "reason": reason,
            "expected_value": round(sum(s["suggested_qty"] * (s["price_inr"] or 0) for s in due))}


def plan_day(replace: bool = True) -> dict:
    ids = [r["Retailer_ID"] for r in db.rows("SELECT Retailer_ID FROM retailer_master")]
    cands = [c for c in (score(i) for i in ids) if c]
    vmax = max((c["value"] for c in cands), default=1) or 1
    for c in cands:
        c["priority"] = round(0.5 * c["urgency"] + 0.3 * c["value"] / vmax + 0.2 * c["follow"], 3)
    cands.sort(key=lambda c: -c["priority"])
    now = datetime.now().isoformat(timespec="seconds")
    with db.write_lock:
        if replace:
            db.execute("DELETE FROM call_queue WHERE status = 'PENDING'")
        for c in cands:
            db.execute("INSERT INTO call_queue(retailer_id, priority, slot, reason, status, created_at, updated_at) "
                       "VALUES(?,?,?,?, 'PENDING', ?, ?)",
                       (c["retailer_id"], c["priority"], c["slot"], c["reason"], now, now))
    skipped = len(ids) - len(cands)
    return {"as_of": DATA_AS_OF, "queued": len(cands), "skipped": skipped, "calls": cands}


def queue() -> list[dict]:
    return db.rows("""SELECT q.id, q.retailer_id, m.Retailer_Name name, m.Preferred_Language language,
                             q.priority, q.slot, q.reason, q.status, q.attempts, q.call_id, c.outcome
                      FROM call_queue q JOIN retailer_master m ON m.Retailer_ID = q.retailer_id
                      LEFT JOIN calls c ON c.call_id = q.call_id
                      ORDER BY q.priority DESC, q.id""")


if __name__ == "__main__":
    plan = plan_day()
    print(f"Queued {plan['queued']} calls, skipped {plan['skipped']} (DNC / nothing due / cooldown)\n")
    for c in plan["calls"]:
        print(f"{c['priority']:.3f}  {c['retailer_id']} {c['name']:<26} slot {c['slot']:<12} "
              f"~Rs{c['expected_value']:>6}  {c['reason']}")
