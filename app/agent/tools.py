"""Tools the LLM can call. Each is a thin wrapper over app.services, so all business
rules are enforced in code. call_id is injected from graph state (never chosen by the
LLM), so one compiled graph safely serves many parallel calls."""
import re
from typing import Annotated

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.prebuilt import InjectedState

from .. import db
from .intents import detect, mentions_box_without_pieces
from .verify import AFFIRM, mentioned_families, norm_pack, pack_sizes, spoken_quantities
from ..services import catalog, orders, outcomes, recommend, retailers

CallId = Annotated[str, InjectedState("call_id")]
Messages = Annotated[list, InjectedState("messages")]


def _retailer_spoke_since(messages: list, tool_name: str | None) -> bool:
    """True if the retailer said something after the last call of `tool_name` (or, with
    None, after the call-connected 'Hello?'). Guards against the LLM acting on its own."""
    humans = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    if tool_name is None:
        return len(humans) >= 2
    calls = [i for i, m in enumerate(messages) if isinstance(m, AIMessage)
             and any(tc["name"] == tool_name for tc in m.tool_calls or [])]
    return bool(calls) and any(h > calls[-1] for h in humans)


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
def confirm_identity(is_correct_retailer: bool, call_id: CallId, messages: Messages,
                     note: str = "") -> dict:
    """Record whether the person on the phone is the named retailer (or authorised to order for it)."""
    if not _retailer_spoke_since(messages, None):
        return {"ok": False, "error": "RETAILER_HAS_NOT_ANSWERED",
                "instruction": "They only said hello. Greet them and ask if you are speaking with the shop."}
    if not is_correct_retailer:
        return {"ok": True, "verified": False,
                "instruction": "Apologise, do NOT share any details, and end the call with outcome WRONG_PERSON."}
    db.execute("UPDATE calls SET verified = 1 WHERE call_id = ?", (call_id,))
    return {"ok": True, "verified": True,
            "instruction": "Identity confirmed; the account brief is now in your context. Ask about "
                           "the first due item with its last quantity. Add NOTHING to the order "
                           "until the retailer names the item and quantity themselves."}


YES_OR_NUMBER = re.compile(r"\d|haan|han\b|ha\b|yes|ok|theek|thik|wahi|same|bhej|हाँ|हां|हा\b|ठीक|वही|भेज|"
                           r"ek|do|teen|char|paanch|das|bees|एक|दो|तीन|चार|पांच|पाँच|दस|बीस|पंद्रह|पचास", re.I)


def _retailer_asked_for(messages: list, sku_id: str) -> bool:
    """The product must come from the retailer: named in their latest message, OR proposed by
    the agent in its previous message and accepted with a yes / a number."""
    p = catalog.get_product(sku_id)
    if not p:
        return True  # unknown SKU: set_item will reject it anyway
    idx = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    if len(idx) < 2:
        return False  # only the call-connected "Hello?"
    last = messages[idx[-1]].content if isinstance(messages[idx[-1]].content, str) else ""
    fams = {a for a, skus in mentioned_families(last) if p["SKU_ID"] in skus}
    if fams:
        return True
    # Like a human rep: the product may have been named a few turns ago ("500 ml ka 20 piece"
    # after talking about Parachute). Accept if it was discussed in the recent conversation
    # (either side, last ~4 retailer turns) AND the retailer's latest message has a yes/number.
    # Still blocks the real failure: adding a suggestion right after "हाँ जी, बोलिए" when the
    # retailer has not engaged with any product yet (that greeting reply has no quantity, and
    # the agent's suggestion alone is not enough unless the retailer answers it with yes/number).
    if not YES_OR_NUMBER.search(last):
        return False
    is_fam = lambda txt: any(p["SKU_ID"] in skus for _, skus in mentioned_families(txt))  # noqa: E731
    # (b) the agent just proposed this product and the retailer answered with yes / a number
    prev_ai = next((m.content for m in reversed(messages[:idx[-1]])
                    if isinstance(m, AIMessage) and isinstance(m.content, str) and m.content.strip()), "")
    if is_fam(prev_ai):
        return True
    # (c) the retailer names the PACK ('500 ml wala', 'ek litre wala') of a product discussed in
    # the last few turns. An old suggestion the retailer never picked up does not qualify.
    if norm_pack(p["Pack_Size"]) in pack_sizes(last):
        start = idx[-4] if len(idx) >= 4 else idx[1]
        recent = " ".join(m.content for m in messages[start:idx[-1]]
                          if isinstance(m, (AIMessage, HumanMessage)) and isinstance(m.content, str))
        if is_fam(recent):
            return True
    # (d) the retailer's answer to a clarifying question: they named the product in their PREVIOUS
    # message ('Parachute 200 ml ke 2 box'), the agent asked 'how many pieces?', and now they
    # answer with the number / pack ('24 piece', '200 ml wali').
    prev_h = messages[idx[-2]].content if len(idx) >= 3 and isinstance(messages[idx[-2]].content, str) else ""
    return is_fam(prev_h) and bool(spoken_quantities(last) or pack_sizes(last))


def _last_exchange(messages: list) -> tuple[str, str]:
    """(retailer's latest message, the agent's message just before it)."""
    idx = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    if not idx:
        return "", ""
    last = messages[idx[-1]].content if isinstance(messages[idx[-1]].content, str) else ""
    prev_ai = next((m.content for m in reversed(messages[:idx[-1]])
                    if isinstance(m, AIMessage) and isinstance(m.content, str) and m.content.strip()), "")
    return last, prev_ai


def _quantity_from_retailer(messages: list, qty: int) -> bool:
    """The number must come from the retailer: said in their latest message ('15 kar do',
    'do darjan'), or proposed by the agent just before and accepted ('पिछली बार 12 लिए थे' ->
    'haan wahi'; 'sirf 13 hain' -> 'jitna hai utna'). The agent never picks a number itself
    (CS11: 'thoda zyada' was saved as the available stock)."""
    last, prev_ai = _last_exchange(messages)
    said = spoken_quantities(last)
    if qty in said:
        return True
    if qty in spoken_quantities(prev_ai) and AFFIRM.search(last):
        return True
    # Answer to a clarifying question that carries no number of its own ('200 ml wali'):
    # the quantity they gave in their previous message still stands.
    idx = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    prev_h = messages[idx[-2]].content if len(idx) >= 3 and isinstance(messages[idx[-2]].content, str) else ""
    return not said and qty in spoken_quantities(prev_h)


def _pack_is_ambiguous(messages: list, p: dict, call_id: str) -> bool:
    """'Parachute ki chhoti bottle' names a brand with several packs but no pack size. Allowed
    only if the pack is in their message or the agent just proposed exactly this pack."""
    if p["SKU_ID"] in {l["sku_id"] for l in orders.cart(call_id)["lines"]}:
        return False  # a change to a line already in the order ('Parachute 20 kar do')
    last, prev_ai = _last_exchange(messages)
    fams = [skus for _, skus in mentioned_families(last) if p["SKU_ID"] in skus]
    if not fams or any(len(s) == 1 for s in fams):
        return False  # not named here (other guard), or named unambiguously ('Set Wet Hair Gel')
    pack = norm_pack(p["Pack_Size"])
    if pack in pack_sizes(last):
        return False
    proposed = any(p["SKU_ID"] in s for _, s in mentioned_families(prev_ai)) and pack in pack_sizes(prev_ai)
    return not proposed


@tool
def get_purchase_history(call_id: CallId) -> dict:
    """Full purchase history with suggested reorder quantities."""
    if not _verified(call_id):
        return NOT_VERIFIED
    rid = db.row("SELECT retailer_id FROM calls WHERE call_id = ?", (call_id,))["retailer_id"]
    return {"ok": True, "items": recommend.reorder_suggestions(rid)}


# ---------- catalogue & stock ----------

@tool
def check_stock(sku_id: str, call_id: CallId) -> dict:
    """Live stock + price of one SKU at the retailer's distributor (with alternatives if out of stock)."""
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
def set_order_item(sku_id: str, quantity_units: int, call_id: CallId, messages: Messages) -> dict:
    """Add a SKU or REPLACE its quantity, in selling units; 0 removes it. Only for what the
    retailer explicitly asked for, when SKU and qty are unambiguous."""
    if not _verified(call_id):
        return NOT_VERIFIED
    if not _retailer_asked_for(messages, sku_id):
        return {"ok": False, "error": "RETAILER_HAS_NOT_ASKED_FOR_THIS",
                "instruction": "Never add items on your own. Only add what the retailer named, or what "
                               "you proposed and they accepted with a yes or a number. Ask them first."}
    last = next((m.content for m in reversed(messages) if isinstance(m, HumanMessage)), "")
    intents = {n for n, _ in detect(last)} if isinstance(last, str) else set()
    if "UNCLEAR" in intents:
        return {"ok": False, "error": "RETAILER_MESSAGE_UNCLEAR",
                "instruction": "Their message was unclear. Add nothing; ask them to repeat product and quantity."}
    p = catalog.get_product(sku_id)
    if p and _pack_is_ambiguous(messages, p, call_id):
        return {"ok": False, "error": "PACK_SIZE_NOT_SPECIFIED",
                "instruction": f"They did not say which {p['Product_Name']} pack. Add nothing; ask which "
                               "pack size (e.g. 200 ml या 500 ml?)."}
    if int(quantity_units) > 0 and not _quantity_from_retailer(messages, int(quantity_units)):
        return {"ok": False, "error": "QUANTITY_NOT_SAID_BY_RETAILER",
                "instruction": "The retailer did not say this number. Never choose a quantity yourself (not "
                               "the stock, not the last order). Ask for the exact number of pieces; you may "
                               "mention the last quantity as a reference."}
    if "QTY_RANGE" in intents:
        return {"ok": False, "error": "QUANTITY_IS_A_RANGE",
                "instruction": "They gave a range or a speech-merged number (e.g. '1520' = '15-20'). "
                               "Add nothing; ask which exact number of pieces, e.g. '15 या 20 piece?'."}
    if isinstance(last, str) and mentions_box_without_pieces(last):
        return {"ok": False, "error": "UNIT_NOT_IN_PIECES",
                "instruction": "They said box/carton/peti. No conversion exists: ask how many pieces."}
    res = _safe(lambda: orders.set_item(call_id, sku_id, int(quantity_units)))
    if res.get("ok"):
        res["next"] = ("Acknowledge this line in a few words, then ask about the next due item or "
                       "'aur kuch?'. Do NOT call get_order_summary until the retailer says they are done.")
    return res


@tool
def remove_order_item(sku_id: str, call_id: CallId) -> dict:
    """Remove a SKU from the current order."""
    if not _verified(call_id):
        return NOT_VERIFIED
    return _safe(lambda: orders.remove_item(call_id, sku_id))


@tool
def get_order_summary(call_id: CallId) -> dict:
    """Current order to READ BACK. Call ONLY after the retailer said they need nothing more."""
    # Business rule enforced in code: offer the one cross-sell exactly once, before the
    # first read-back, if the retailer has ordered something and it isn't already in the cart.
    call = db.row("SELECT retailer_id, xsell_offered FROM calls WHERE call_id = ?", (call_id,))
    cart = orders.cart(call_id)
    if call and not call["xsell_offered"] and cart["lines"]:
        db.execute("UPDATE calls SET xsell_offered = 1 WHERE call_id = ?", (call_id,))
        xs = recommend.cross_sell(call["retailer_id"])
        if xs and xs["sku_id"] not in {l["sku_id"] for l in cart["lines"]}:
            # Return the order AND the offer: if the retailer asked "total?", the agent answers
            # it first, then makes the one cross-sell (one question).
            return {"ok": True, "order_so_far": cart["lines"], "total_inr": cart["total_inr"],
                    "cross_sell_first": xs,
                    "instruction": "Briefly answer with the order total if they asked; then make ONE short, "
                                   f"friendly cross-sell suggestion for {xs['name']} ({xs['price_inr']:.0f} "
                                   f"rupees), reason: {xs['reason']}. If they accept, ask quantity and add it. "
                                   "Either way, then call get_order_summary again to read back."}
    return _safe(lambda: orders.read_back(call_id))


@tool
def place_order(retailer_confirmed: bool, call_id: CallId, messages: Messages) -> dict:
    """Finalise the order after the retailer explicitly said yes to the latest read-back."""
    if not retailer_confirmed:
        return {"ok": False, "error": "Retailer has not explicitly confirmed."}
    # Code, not trust: the retailer must have answered AFTER the read-back, and with a yes
    # (CS17: on 'bas itna hi' the model read back and placed in the same turn).
    last, _ = _last_exchange(messages)
    hi = max((i for i, m in enumerate(messages) if isinstance(m, HumanMessage)), default=-1)
    read_back_before = any(isinstance(m, AIMessage) and any(tc["name"] == "get_order_summary"
                                                            for tc in m.tool_calls or [])
                           for m in messages[:hi])
    if not read_back_before or not AFFIRM.search(last) \
            or re.search(r"\bnahi|nahin|नहीं|\bno\b|ruko|रुको", last, re.I):
        return {"ok": False, "error": "NO_YES_TO_READ_BACK",
                "instruction": "Read the order back (from get_order_summary) and ask 'क्या main यह order "
                               "place कर दूँ?'. Place it only after their clear yes in the NEXT message."}
    res = _safe(lambda: orders.place_order(call_id))
    if res.get("ok"):
        o = res["order"]
        res = {"ok": True, "order_id": o["order_id"], "total_inr": o["total_order_value_inr"],
               "instruction": "Order placed (it can no longer be changed). Tell them it is placed. If "
                              "their last message also asked something, answer it now. Then thank "
                              "them, say goodbye and call end_call(ORDER_PLACED). Never promise a "
                              "delivery date."}
    return res


# ---------- exceptions & outcomes ----------

@tool
def schedule_callback(requested_time: str, reason: str, call_id: CallId) -> dict:
    """Create a callback task at the retailer's requested time."""
    return outcomes.schedule_callback(call_id, requested_time, reason)


@tool
def escalate_to_human(category: str, details: str, call_id: CallId) -> dict:
    """Hand over to a human rep. category: HUMAN_REQUEST, COMPLAINT, DISCOUNT_REQUEST, PRODUCT_QUERY, OTHER."""
    return outcomes.escalate(call_id, category, details)


@tool
def mark_do_not_call(reason: str, call_id: CallId) -> dict:
    """Retailer asked not to be called again."""
    return outcomes.mark_dnc(call_id, reason)


@tool
def log_market_insight(insight: str, call_id: CallId) -> dict:
    """Save market intelligence (competitor offers, demand trends)."""
    return outcomes.log_insight(call_id, insight)


@tool
def end_call(outcome: str, summary: str, call_id: CallId) -> dict:
    """Close the call. outcome: ORDER_PLACED, CALLBACK, NO_ORDER, ESCALATED, COMPLAINT_LOGGED,
    DO_NOT_CALL, WRONG_PERSON. summary: 1-2 lines saved as memory for the next call."""
    return outcomes.end_call(call_id, outcome, summary)


ALL_TOOLS = [
    confirm_identity, get_purchase_history, check_stock, set_order_item, remove_order_item,
    get_order_summary, place_order, schedule_callback, escalate_to_human, mark_do_not_call,
    log_market_insight, end_call,
]
