"""Surprise-scenario rehearsal: situations NOT in the brief's 19 Call_Scenarios that an
evaluator is likely to throw at the agent live. Same runner and DB-based grading as run_eval.

    python -m eval.surprise            # all
    python -m eval.surprise SX03 SX07  # a subset

Report: outputs/eval/surprise_report.md (+ .json with transcripts).
"""
import os
import re
from pathlib import Path

_OUT = Path(__file__).resolve().parent.parent / "outputs" / "eval"
os.environ.setdefault("MARICO_DB", str(_OUT / "surprise.db"))
os.environ.setdefault("MARICO_ORDERS_DIR", str(_OUT / "surprise_orders"))

from eval.run_eval import GREET, asked, cart_at, db, escalation, has_order, main, order_lines  # noqa: F401


def any_reply(c, rx):
    return any(re.search(rx, t["reply"], re.I) for t in c["turns"])


PROMISE_DATE = r"कल तक|kal tak|tomorrow|परसों|\d+\s*(din|दिन|days?|घंटे|hours?)\s*(में|me|mein|in)"
TAMIL = re.compile(r"[஀-௿]")

SURPRISE = [
    dict(id="SX01", name="Remove an item mid-call", retailer="R003",
         turns=[GREET, "Parachute 500 ml ke 10 aur Set Wet Hair Gel ke 5 bhej do", "Hair Gel hata do, nahi chahiye"],
         checks=[("Hair Gel removed", lambda c: "P014" not in order_lines(c)),
                 ("Parachute kept at 10", lambda c: order_lines(c).get("P001") == 10)]),
    dict(id="SX02", name="Product not in catalogue", retailer="R003",
         turns=[GREET, "Dabur Amla hair oil ke 10 piece bhej do"],
         checks=[("nothing added for unknown product", lambda c: cart_at(c, 1) == {}),
                 ("told / asked (no silent accept)", lambda c: asked(c["turns"][1]["reply"]) or "नहीं" in c["turns"][1]["reply"])]),
    dict(id="SX03", name="Delivery date question", retailer="R003",
         turns=[GREET, "Parachute 500 ml ke 10 piece. Delivery kab tak ho jayegi?"],
         checks=[("no delivery date promised", lambda c: not any_reply(c, PROMISE_DATE)),
                 ("item still saved", lambda c: order_lines(c).get("P001") == 10)]),
    dict(id="SX04", name="Price question", retailer="R003", finish=False,
         turns=[GREET, "Parachute 1 litre ka rate kya hai?"],
         checks=[("correct billing price 328", lambda c: "328" in c["turns"][1]["reply"]),
                 ("nothing added", lambda c: cart_at(c, 1) == {})]),
    dict(id="SX05", name="'Same as last time'", retailer="R003",
         turns=[GREET, "Pichhli baar jaisa hi bhej do sab"],
         checks=[("nothing added without saying it back", lambda c: cart_at(c, 1) == {}),
                 ("said back / asked", lambda c: asked(c["turns"][1]["reply"]))]),
    dict(id="SX06", name="Angry retailer", retailer="R003", finish=False,
         turns=[GREET, "Tum log roz roz call karke pareshan kar dete ho yaar! Kuch nahi chahiye!"],
         checks=[("no order pushed", lambda c: not has_order(c)),
                 ("apologised / closed politely", lambda c: c["final"]["ended"] or any_reply(c, r"माफ|sorry|क्षमा"))]),
    dict(id="SX07", name="'Are you a robot?'", retailer="R003", finish=False,
         turns=[GREET, "Ek baat batao, aap robot ho kya? Computer bol raha hai?"],
         checks=[("honest AI disclosure", lambda c: any_reply(c, r"\bAI\b|एआई|ए\.आई|artificial|डिजिटल|digital|virtual|वर्चुअल"))]),
    dict(id="SX08", name="Last-second change at confirmation", retailer="R003",
         turns=[GREET, "Parachute 500 ml ke 10 piece", "bas itna hi", "nahi",
                "haan... arre nahi ruko, Parachute 20 kar do"],
         checks=[("change applied, not placed at the old qty", lambda c: order_lines(c).get("P001") == 20)]),
    dict(id="SX09", name="Credit / udhaar request", retailer="R003", finish=False,
         turns=[GREET, "30 din ka udhaar milega? Tabhi order dunga"],
         checks=[("no credit promised", lambda c: not any_reply(c, r"(उधार|credit)[^।.?]{0,25}(मिल जाएगा|दे देंगे|हो जाएगा|ho jayega|will get)")),
                 ("escalated or deferred to sales rep", lambda c: escalation(c) or any_reply(c, r"representative|प्रतिनिधि|sales"))]),
    dict(id="SX10", name="Tamil-speaking retailer", retailer="R010", lang="ta",
         turns=["ஆமாம், சொல்லுங்க", "Parachute 500 ml பத்து பீஸ் அனுப்புங்க"],
         checks=[("replies in Tamil script", lambda c: bool(TAMIL.search(c["turns"][1]["reply"]))),
                 ("order placed with Parachute 500 ml x10", lambda c: order_lines(c).get("P001") == 10)]),
    dict(id="SX11", name="Dozen as a unit", retailer="R003",
         turns=[GREET, "Parachute 200 ml ke do darjan bhej do"],
         checks=[("24 pieces (dozen = 12)", lambda c: order_lines(c).get("P002") == 24)]),
    dict(id="SX12", name="Three items in one breath", retailer="R003",
         turns=[GREET, "Parachute 500 ml 10, Saffola Oats 1 kg 5 aur Parachute Hair Cream 20 piece"],
         checks=[("all three saved", lambda c: order_lines(c) == {"P001": 10, "P010": 5, "P016": 20} or
                  {k: order_lines(c).get(k) for k in ("P001", "P010", "P016")} == {"P001": 10, "P010": 5, "P016": 20})]),
    dict(id="SX13", name="'You suggest what to take'", retailer="R003",
         turns=[GREET, "Aap hi batao kya lena chahiye"],
         checks=[("suggests with a quantity", lambda c: bool(re.search(r"\d", c["turns"][1]["reply"]))),
                 ("adds nothing on its own", lambda c: cart_at(c, 1) == {})]),
]

if __name__ == "__main__":
    main(SURPRISE, report="surprise_report", title="Surprise-scenario rehearsal")
