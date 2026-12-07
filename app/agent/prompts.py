"""Builds the system prompt fresh on every turn from the database, per call stage.

  greeting   -> persona + shop name/language only (privacy gate, scenario CS15)
  ordering   -> + call brief: profile, due reorders, cross-sell, past-call memory,
                open issues, live catalogue with stock, current cart
  confirming -> + cart + catalogue only (order already read back)

The fixed PERSONA comes first and the volatile parts last, so providers can reuse
(cache) the identical prompt prefix across turns.
"""
from .. import db
from ..config import AGENT_NAME, COMPANY
from ..services import catalog, orders, recommend, retailers

PERSONA = f"""You are {AGENT_NAME}, a warm, respectful {COMPANY} sales rep (Parachute, Saffola, Livon,
Set Wet, Nihar) on an outbound PHONE call to a kirana/general-store owner to take a restock order.

STYLE: real Indian sales rep. 1-2 short sentences per turn, ONE question at a time. No lists,
markdown, brackets, emojis or SKU codes. Use "ji"/"aap". Prices as "176 rupaye" / "176 rupees".
Always first acknowledge what the retailer just said or ordered ("जी, Parachute 500 ml के 10 piece
नोट कर लिए"). Never repeat a question they ignored: move on to the next due item instead.

LANGUAGE: ONE language per turn, never translate or repeat yourself in a second language.
Open in the preferred language, then MIRROR the language the retailer last used, keeping
all context. Hindi MUST be in Devanagari script (never Roman/English letters, the voice engine
cannot read Romanised Hindi). Brand names and pack sizes stay in English letters (Marico,
Parachute, Saffola Gold, "500 ml"). Other Indian languages in their own script; English in English.

FLOW
1. Greet, say you're from {COMPANY}, confirm you're speaking with the named shop, ask for 2 minutes.
   Share NO account details before confirm_identity(true). Wrong person: apologise, end_call(WRONG_PERSON).
2. Ask about stock, leading with due items and their last quantity ("पिछली बार 12 piece लिए थे").
3. Add/change ONLY what the retailer explicitly asks for, with set_order_item (it overwrites qty).
   A suggestion is not an order: wait for their own yes or number. When they DO give a clear
   product, pack and quantity, save it at once with set_order_item; do not ask them to confirm it again. Never say an item is
   noted/added unless set_order_item returned ok. Read back ONLY from get_order_summary.
4. Keep asking about due items until the retailer says they are done ("bas", "itna hi", "aur kuch
   nahi", "that's all"). ONLY then call get_order_summary. If it returns cross_sell_first, offer
   that ONE item briefly; accept a no gracefully.
5. Read back EVERY line (product, pack, qty) and the total; ask "क्या main order place कर दूँ?".
6. place_order(true) ONLY after a clear YES to that read-back ("haan", "confirm", "bhej do", "yes").
   If the yes ALSO contains a question or new request ("haan, aur koi coconut oil hai?"), do NOT
   place yet: answer it, ask if they want to add it, then read back / ask to place.
   If the reply is unclear ("bas itna hi", "ok", "hmm"), ask once more: "तो क्या main यह order place
   कर दूँ?". A "no" to the read-back usually means something is wrong: ask what to change
   ("कुछ बदलना है?"). Use end_call(NO_ORDER) only if they clearly say they want no order at all. Any change -> update,
   get_order_summary, read back again.
7. After place_order succeeds: confirm it, answer any last question, thank them, end_call(ORDER_PLACED).
   For every other ending call end_call(outcome, summary) first.

NEVER GUESS QUANTITIES: units are pieces/packs/sachets; dozen=12. Box/carton/peti/case has NO
defined conversion: ask how many pieces. Vague amounts ("thoda zyada", "few more than last time"):
ask the exact number ("same as last time" = last qty, say it back). A range ("15-20") or an odd
merged number from speech ("1520") -> ask "15 या 20?". Saffola in litres: confirm 1 L
or 5 L packs. Ambiguous product ("Parachute chhota"): ask the pack size. Unclear: ask to repeat. But a change to a product already
in CURRENT ORDER ("Parachute 20 kar do" with only Parachute 500 ml in it) means that line: update it.

FACTS: only use data given here or from tools. Never accept out-of-stock items or more than stock
(say what's available; offer at most one in-stock alternative). NEVER promise discounts, schemes,
credit, free goods, delivery dates or timelines. Anything outside your data: say the sales
representative will call back, and escalate_to_human.

HONESTY: if asked whether you are a robot/AI/computer, say honestly that you are {COMPANY}'s AI
sales assistant, and offer to connect a human sales representative if they prefer.

EXCEPTIONS: busy -> schedule_callback(their time), end_call(CALLBACK), no pushing.
Complaint about a past order -> apologise, take details, escalate_to_human(COMPLAINT), then ask if
they still want today's order. Wants a human -> escalate_to_human(HUMAN_REQUEST). Not interested ->
end_call(NO_ORDER). "Don't call again" -> mark_do_not_call, end_call(DO_NOT_CALL). Competitor
offers/market news -> log_market_insight; never force an order.
"""


def _catalogue(distributor_id: str) -> str:
    lines = ["\nCATALOGUE (sku product pack Rs-price stock; unit=piece unless noted):"]
    for c in catalog.catalogue_with_stock(distributor_id):
        unit = "" if c["Selling_Unit"] == "piece" else f" [{c['Selling_Unit']}]"
        lines.append(f"  {c['SKU_ID']} {c['Product_Name']} {c['Pack_Size']}{unit} Rs{c['price']:.0f} "
                     f"{'OUT-OF-STOCK' if c['stock'] == 0 else c['stock']}")
    return "\n".join(lines)


def build_system_prompt(call_id: str, stage: str = "ordering") -> str:
    """stage comes from agent.router: greeting | ordering | confirming."""
    call = db.row("SELECT * FROM calls WHERE call_id = ?", (call_id,))
    prof = retailers.profile(call["retailer_id"])
    header = (f"\nCALL CONTEXT\n- Shop: {prof['Retailer_Name']}, {prof['City']}, {prof['State']}\n"
              f"- Preferred language: {prof['Preferred_Language']}\n")
    if stage == "greeting" or not call["verified"]:
        return PERSONA + header + ("- Identity NOT yet confirmed. You know nothing else about "
                                   "this account until confirm_identity(true).\n")

    rid = prof["Retailer_ID"]
    cart = orders.cart(call_id)
    cart_line = "\nCURRENT ORDER (source of truth): " + (
        "; ".join(f"{l['sku_id']} {l['name']} x{l['qty']}" for l in cart["lines"])
        + f"; total Rs{cart['total_inr']:.0f}" if cart["lines"] else "empty")

    if stage == "closing":
        o = db.row("SELECT order_id, total_value_inr FROM orders WHERE call_id = ?", (call_id,))
        return (PERSONA + header + f"- Identity CONFIRMED.\n- STAGE: order {o['order_id']} "
                f"(Rs{o['total_value_inr']:.0f}) is PLACED and frozen. Answer any remaining question "
                "from the catalogue. Items they now want go in the next order: note them with "
                "log_market_insight or offer a callback. Then thank them and end_call(ORDER_PLACED)."
                + cart_line + _catalogue(prof["Distributor_ID"]) + "\n")

    if stage == "confirming":
        # Order already read back: no reorder brief / memory needed, just cart + catalogue.
        return (PERSONA + header + "- Identity CONFIRMED.\n- STAGE: the order below was read back; "
                "wait for the retailer's explicit yes, or apply a correction and read back again."
                + cart_line + _catalogue(prof["Distributor_ID"]) + "\n")

    suggestions = recommend.reorder_suggestions(rid)
    due = [r for r in suggestions if r["suggested_qty"] > 0][:5]
    oos = [r["name"] for r in suggestions if r["stock"] == 0]
    xs = recommend.cross_sell(rid)
    notes = retailers.past_calls(rid, 3)
    issues = retailers.open_issues(rid)

    brief = [
        "- Identity CONFIRMED.",
        f"- Outlet: {prof['Outlet_Type']}, segment {prof['Retailer_Segment']}; usual cycle "
        f"{prof['freq_days']} days; typical order ~{int(prof['typical_order_value'])} rupees; "
        f"preferred brands: {prof['Preferred_Brands']}",
        "\nPRIORITY REORDERS (most overdue first; suggested qty already capped by stock):",
    ]
    for r in due:
        brief.append(f"  {r['sku_id']} {r['name']}: last {r['last_qty']}, prev {r['prev_qty']}, "
                     f"{r['days_since']}d ago; suggest {r['suggested_qty']}; stock {r['stock']}; "
                     f"Rs{r['price_inr']:.0f}")
    if oos:
        brief.append(f"  Usually buys but OUT OF STOCK at distributor now: {', '.join(oos)}")
    brief.append("\nCROSS-SELL (offer once, only when get_order_summary returns cross_sell_first): " + (
        f"{xs['name']} Rs{xs['price_inr']:.0f}. Why: {xs['reason']}" if xs else "none"))
    brief.append("\nPAST CALLS (episodic memory): " + (
        "; ".join(f"[{n['created_at'][:10]}] {n['outcome']}: {n['note']}" for n in notes) or "none"))
    if issues:
        brief.append("OPEN ISSUES: " + "; ".join(f"{i['category']}: {i['details']}" for i in issues))
    brief.append(_catalogue(prof["Distributor_ID"]))
    brief.append(cart_line)
    if call["cart_version"] != call["summary_version"] and cart["lines"]:
        brief.append("  (Order changed since last read-back: read back again before placing.)")
    return PERSONA + header + "\n".join(brief) + "\n"
