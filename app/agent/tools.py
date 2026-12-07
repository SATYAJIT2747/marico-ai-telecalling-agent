"""Tools the LLM can call. Each is a thin wrapper over app.services, so all business
rules are enforced in code. call_id is injected from graph state (never chosen by the
LLM), so one compiled graph safely serves many parallel calls."""
from typing import Annotated

from langchain_core.tools import tool
from langgraph.prebuilt import InjectedState

from .. import db
from ..services import catalog, orders, outcomes, recommend, retailers

CallId = Annotated[str, InjectedState("call_id")]


def _verified(call_id: str) -> bool:
    r = db.row("SELECT verified FROM calls WHERE call_id = ?", (call_id,))
    return bool(r and r["verified"])


NOT_VERIFIED = {"ok": False, "error": "IDENTITY_NOT_VERIFIED",
                "instruction": "First confirm you are speaking with the retailer (confirm_identity). "
                               "Do not reveal any account details before that."}


def _safe(fn):
    try:
        return fn()
    except orders.OrderError as e:
        return {"ok": False, "error": str(e)}


# ---------- identity & memory ----------

@tool
def confirm_identity(is_correct_retailer: bool, call_id: CallId, note: str = "") -> dict:
    """Record whether the person on the phone is the intended retailer/shop owner (or someone
    authorised to order for that shop). Call this as soon as they confirm or deny."""
    if not is_correct_retailer:
        return {"ok": True, "verified": False,
                "instruction": "Apologise, do NOT share any details, and end the call with outcome WRONG_PERSON."}
    db.execute("UPDATE calls SET verified = 1 WHERE call_id = ?", (call_id,))
    return {"ok": True, "verified": True,
            "instruction": "Identity confirmed. The retailer's account brief is now in your context."}


@tool
def get_purchase_history(call_id: CallId) -> dict:
    """Full SKU-level purchase history for this retailer with suggested reorder quantities."""
    if not _verified(call_id):
        return NOT_VERIFIED
    rid = db.row("SELECT retailer_id FROM calls WHERE call_id = ?", (call_id,))["retailer_id"]
    return {"ok": True, "items": recommend.reorder_suggestions(rid)}


# ---------- catalogue & stock ----------

@tool
def check_stock(sku_id: str, call_id: CallId) -> dict:
    """Live stock and price of one SKU at this retailer's distributor, with in-stock
    alternatives if it is unavailable."""
    c = db.row("""SELECT m.Distributor_ID d FROM calls c JOIN retailer_master m
                  ON m.Retailer_ID = c.retailer_id WHERE c.call_id = ?""", (call_id,))
    p = catalog.get_product(sku_id)
    if not p:
        return {"ok": False, "error": f"Unknown SKU {sku_id}"}
    stock = catalog.stock_of(c["d"], p["SKU_ID"])
    out = {"ok": True, "sku_id": p["SKU_ID"], "name": catalog.label(p), "available_units": stock,
           "price_inr": float(p["Distributor_Billing_Price_INR"]), "mrp_inr": float(p["MRP_INR"]),
           "selling_unit": p["Selling_Unit"]}
    if stock == 0:
        out["alternatives"] = catalog.alternatives(c["d"], p["SKU_ID"])
    return out


# ---------- order cart ----------

@tool
def set_order_item(sku_id: str, quantity_units: int, call_id: CallId) -> dict:
    """Add a SKU to the order or REPLACE its quantity (use this for changes like
    'make it 15 instead of 10'). quantity_units is in selling units (pieces / packs /
    sachets). quantity_units = 0 removes the item. Only call when SKU and exact quantity
    are both unambiguous."""
    if not _verified(call_id):
        return NOT_VERIFIED
    return _safe(lambda: orders.set_item(call_id, sku_id, int(quantity_units)))


@tool
def remove_order_item(sku_id: str, call_id: CallId) -> dict:
    """Remove a SKU from the current order."""
    if not _verified(call_id):
        return NOT_VERIFIED
    return _safe(lambda: orders.remove_item(call_id, sku_id))


@tool
def get_order_summary(call_id: CallId) -> dict:
    """Get the current order (lines + total value) to READ BACK to the retailer.
    Must be called after the last change and before place_order."""
    # Business rule enforced in code: offer the one cross-sell exactly once, before the
    # first read-back, if the retailer has ordered something and it isn't already in the cart.
    call = db.row("SELECT retailer_id, xsell_offered FROM calls WHERE call_id = ?", (call_id,))
    cart = orders.cart(call_id)
    if call and not call["xsell_offered"] and cart["lines"]:
        db.execute("UPDATE calls SET xsell_offered = 1 WHERE call_id = ?", (call_id,))
        xs = recommend.cross_sell(call["retailer_id"])
        if xs and xs["sku_id"] not in {l["sku_id"] for l in cart["lines"]}:
            return {"ok": True, "cross_sell_first": xs,
                    "instruction": "Before reading back, make ONE short, friendly cross-sell suggestion "
                                   f"for {xs['name']} ({xs['price_inr']:.0f} rupees) with this reason: "
                                   f"{xs['reason']}. If they accept, ask quantity and add it. Either way, "
                                   "then call get_order_summary again to read back."}
    return _safe(lambda: orders.read_back(call_id))


@tool
def place_order(retailer_confirmed: bool, call_id: CallId) -> dict:
    """Finalise the order. Only call after you read back the latest summary AND the retailer
    explicitly said yes to that exact summary."""
    if not retailer_confirmed:
        return {"ok": False, "error": "Retailer has not explicitly confirmed."}
    return _safe(lambda: orders.place_order(call_id))


# ---------- exceptions & outcomes ----------

@tool
def schedule_callback(requested_time: str, reason: str, call_id: CallId) -> dict:
    """Create a callback task, e.g. retailer is busy and asks to be called after 5 PM."""
    return outcomes.schedule_callback(call_id, requested_time, reason)


@tool
def escalate_to_human(category: str, details: str, call_id: CallId) -> dict:
    """Hand over to a human sales representative. category: HUMAN_REQUEST, COMPLAINT,
    DISCOUNT_REQUEST, PRODUCT_QUERY, OTHER. Use for complaints about past orders, explicit
    requests for a person, or questions you cannot answer from the data."""
    return outcomes.escalate(call_id, category, details)


@tool
def mark_do_not_call(reason: str, call_id: CallId) -> dict:
    """Retailer asked not to be called again. Records the do-not-call flag."""
    return outcomes.mark_dnc(call_id, reason)


@tool
def log_market_insight(insight: str, call_id: CallId) -> dict:
    """Save useful market intelligence the retailer mentions (competitor promotions,
    demand trends, new products customers ask for)."""
    return outcomes.log_insight(call_id, insight)


@tool
def end_call(outcome: str, summary: str, call_id: CallId) -> dict:
    """Close the call. outcome: ORDER_PLACED, CALLBACK, NO_ORDER, ESCALATED,
    COMPLAINT_LOGGED, DO_NOT_CALL, WRONG_PERSON. summary: 1-2 lines for the next caller
    (this becomes the retailer's call memory)."""
    return outcomes.end_call(call_id, outcome, summary)


ALL_TOOLS = [
    confirm_identity, get_purchase_history, check_stock, set_order_item, remove_order_item,
    get_order_summary, place_order, schedule_callback, escalate_to_human, mark_do_not_call,
    log_market_insight, end_call,
]
