"""Deterministic stage router (no LLM call, zero added latency).

Each turn, the call's stage is derived from structured state in the database and the
LLM is shown ONLY the tools (and context) that stage needs:
  * smaller prompt  -> fewer tokens, faster, cheaper
  * fewer tools     -> fewer wrong / premature tool calls (e.g. place_order can't even be
                       called before the order has been read back)
"""
from .. import db
from .tools import (
    check_stock, confirm_identity, end_call, escalate_to_human, get_order_summary,
    get_purchase_history, log_market_insight, mark_do_not_call, place_order, remove_order_item,
    schedule_callback, set_order_item,
)

EXIT_TOOLS = [schedule_callback, escalate_to_human, mark_do_not_call, end_call]

STAGE_TOOLS = {
    # Not yet verified: only identity + polite exits. No account data reachable.
    "greeting": [confirm_identity] + EXIT_TOOLS,
    # Building the order.
    "ordering": [set_order_item, remove_order_item, check_stock, get_order_summary,
                 get_purchase_history, log_market_insight] + EXIT_TOOLS,
    # Order read back, awaiting a yes: confirm, or correct and read back again.
    "confirming": [place_order, set_order_item, remove_order_item, check_stock,
                   get_order_summary, log_market_insight] + EXIT_TOOLS,
    # Order placed, call still open: answer last questions, then end_call. The order is
    # frozen (no cart tools exist in this stage).
    "closing": [check_stock, log_market_insight, schedule_callback, escalate_to_human, end_call],
}


def stage(call_id: str) -> str:
    c = db.row("SELECT verified, cart_version, summary_version FROM calls WHERE call_id = ?",
               (call_id,))
    if not c or not c["verified"]:
        return "greeting"
    if db.row("SELECT 1 FROM orders WHERE call_id = ?", (call_id,)):
        return "closing"
    has_items = db.row("SELECT 1 FROM cart_items WHERE call_id = ? LIMIT 1", (call_id,))
    if has_items and c["summary_version"] == c["cart_version"]:
        return "confirming"
    return "ordering"
