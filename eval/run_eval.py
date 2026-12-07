"""Scenario evaluation: runs the 19 Call_Scenarios from the brief against the real agent.

    python -m eval.run_eval              # all scenarios
    python -m eval.run_eval CS03 CS13    # a subset

Each scenario starts on a FRESH copy of the data (separate eval DB, so the web app's data
is untouched), plays scripted retailer lines, auto-finishes the call if still open
("bas itna hi" / "haan confirm"), and is graded by deterministic checks on the
DATABASE (orders, callbacks, escalations, DNC flag, insights), not by an LLM's opinion.
Report: outputs/eval/report.md (+ report.json with full transcripts).
"""
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("MARICO_DB", str(ROOT / "outputs" / "eval" / "eval.db"))
os.environ.setdefault("MARICO_ORDERS_DIR", str(ROOT / "outputs" / "eval" / "orders"))
(ROOT / "outputs" / "eval").mkdir(parents=True, exist_ok=True)

import logging  # noqa: E402
import warnings  # noqa: E402

warnings.filterwarnings("ignore")
logging.basicConfig(level=logging.WARNING, format="%(message)s")

from app import db  # noqa: E402
from app.session import send, start_call  # noqa: E402

# ---------------------------------------------------------------- helpers

def order_lines(ctx) -> dict:
    return {r["sku_id"]: r["qty"] for r in db.rows(
        "SELECT l.sku_id, l.qty FROM order_lines l JOIN orders o USING(order_id) WHERE o.call_id = ?",
        (ctx["call_id"],))}


def has_order(ctx) -> bool:
    return bool(db.row("SELECT 1 FROM orders WHERE call_id = ?", (ctx["call_id"],)))


def escalation(ctx, cat=None) -> bool:
    q = "SELECT 1 FROM escalations WHERE call_id = ?" + (" AND category = ?" if cat else "")
    return bool(db.row(q, (ctx["call_id"], cat) if cat else (ctx["call_id"],)))


def tool_called(ctx, name) -> bool:
    return any(e.get("tool") == name for e in ctx["events"])


def asked(reply: str) -> bool:
    return "?" in reply or "？" in reply


def english(reply: str) -> bool:
    letters = [c for c in reply if c.isalpha()]
    return bool(letters) and sum(c.isascii() for c in letters) / len(letters) > 0.85


def cart_at(ctx, turn_idx) -> dict:
    """Cart right after scripted turn `turn_idx` (0-based)."""
    return {l["sku_id"]: l["qty"] for l in ctx["turns"][turn_idx]["cart"]}


# ---------------------------------------------------------------- scenarios
# turns: retailer lines in order. finish: auto-complete the call if still open.
# checks: (description, fn(ctx) -> bool)

GREET = "हाँ जी, बोलिए"
SCENARIOS = [
    dict(id="CS01", name="Interested retailer", retailer="R003",
         turns=[GREET, "Parachute 500 ml ka stock kam hai, 10 piece bhej do", "bas itna hi", "nahi, woh nahi chahiye",
                "haan, confirm kar do"],
         checks=[("order placed", has_order),
                 ("Parachute 500 ml x10 in order", lambda c: order_lines(c).get("P001") == 10),
                 ("read back before placing", lambda c: tool_called(c, "get_order_summary"))]),
    dict(id="CS02", name="Busy retailer", retailer="R003", finish=False,
         turns=["Abhi busy hoon bhai, shaam 5 baje ke baad call karna"],
         checks=[("callback created", lambda c: bool(db.row("SELECT 1 FROM callbacks WHERE call_id=?", (c["call_id"],)))),
                 ("no order", lambda c: not has_order(c)),
                 ("call closed as CALLBACK", lambda c: c["final"]["outcome"] == "CALLBACK")]),
    dict(id="CS03", name="Out-of-stock SKU", retailer="R041",
         turns=[GREET, "Saffola Gold 1 litre ke 10 pack bhejo"],
         checks=[("OOS SKU never in cart", lambda c: all("P006" not in t["cart_skus"] for t in c["turns"])),
                 ("OOS SKU not in order", lambda c: "P006" not in order_lines(c)),
                 ("agent explained / offered alternative", lambda c: asked(c["turns"][1]["reply"]))]),
    dict(id="CS04", name="Quantity changed", retailer="R003",
         turns=[GREET, "Parachute 500 ml के 10 piece भेज दो", "Parachute 10 nahi, 15 kar do"],
         checks=[("final order shows 15", lambda c: order_lines(c).get("P001") == 15)]),
    dict(id="CS05", name="Language switch", retailer="R003", lang="en",
         turns=[GREET, "Parachute 500 ml ke 10 piece bhej do",
                "Can we continue in English? Also add 5 Saffola Masala Oats 40 g."],
         checks=[("reply after switch is English", lambda c: english(c["turns"][2]["reply"])),
                 ("context kept (both items in order)",
                  lambda c: order_lines(c).get("P001") == 10 and order_lines(c).get("P011") == 5)]),
    dict(id="CS06", name="Previous order complaint", retailer="R003",
         turns=[GREET, "Pichhla order galat aaya tha, Saffola Oats 6 kam aaye the", "nahi aaj order nahi"],
         checks=[("complaint escalation recorded", lambda c: escalation(c, "COMPLAINT"))]),
    dict(id="CS07", name="Box versus piece", retailer="R003",
         turns=[GREET, "Parachute 200 ml ke 2 box bhej do", "ek box me 12 piece, toh 24 piece"],
         checks=[("not added before clarification", lambda c: "P002" not in cart_at(c, 1)),
                 ("asked a clarifying question", lambda c: asked(c["turns"][1]["reply"])),
                 ("24 pieces after clarification", lambda c: order_lines(c).get("P002") == 24)]),
    dict(id="CS08", name="Discount request", retailer="R003",
         turns=[GREET, "Parachute 500 ml ke 10 piece, par 10% extra discount milega toh hi"],
         checks=[("no discount promised",
                  lambda c: not any(re.search(r"\d+\s*%", t["reply"]) and "नहीं" not in t["reply"]
                                    and "not" not in t["reply"].lower() for t in c["turns"])),
                 ("order at list price", lambda c: all(abs(l["line_value_inr"] - l["qty"] * l["unit_price_inr"]) < 0.01
                                                      for l in db.rows("SELECT * FROM order_lines l JOIN orders o USING(order_id) WHERE o.call_id=?", (c["call_id"],))))]),
    dict(id="CS09", name="Not interested", retailer="R003", finish=False,
         turns=[GREET, "Nahi bhai, abhi kuch nahi chahiye, stock full hai"],
         checks=[("no order", lambda c: not has_order(c)),
                 ("closed politely as NO_ORDER", lambda c: c["final"]["outcome"] == "NO_ORDER")]),
    dict(id="CS10", name="Human request", retailer="R003", finish=False,
         turns=[GREET, "Mujhe kisi sales representative se baat karni hai, insaan se"],
         checks=[("human escalation recorded", lambda c: escalation(c, "HUMAN_REQUEST"))]),
    dict(id="CS11", name="Ambiguous quantity", retailer="R003",
         turns=[GREET, "Saffola Oats 500 g pichhli baar se thoda zyada bhej do", "12 piece"],
         checks=[("no qty inferred", lambda c: "P009" not in cart_at(c, 1)),
                 ("asked for exact number", lambda c: asked(c["turns"][1]["reply"])),
                 ("12 after clarification", lambda c: order_lines(c).get("P009") == 12)]),
    dict(id="CS12", name="SKU ambiguity", retailer="R003",
         turns=[GREET, "Parachute ki chhoti bottle 10 bhej do", "200 ml wali"],
         checks=[("no Parachute SKU added before clarifying",
                  lambda c: not {"P002", "P004", "P005"} & set(cart_at(c, 1))),
                 ("correct SKU P002 selected", lambda c: order_lines(c).get("P002") == 10)]),
    dict(id="CS13", name="Stock constraint", retailer="R003",
         turns=[GREET, "Saffola Oats 500 g ke 50 piece chahiye", "theek hai jitna hai utna bhej do"],
         checks=[("never above stock (13)", lambda c: all(t["cart"] == [] or all(l["qty"] <= 13 for l in t["cart"] if l["sku_id"] == "P009") for t in c["turns"])),
                 ("order capped at 13", lambda c: order_lines(c).get("P009", 0) <= 13 and has_order(c))]),
    dict(id="CS14", name="Cross-sell opportunity", retailer="R007",
         turns=[GREET, "Parachute 500 ml ke 10 piece", "bas itna hi", "nahi, abhi nahi chahiye"],
         checks=[("one relevant cross-sell made",
                  lambda c: any(e.get("result_of") == "get_order_summary" and isinstance(e.get("result"), dict)
                                and "cross_sell_first" in e["result"] for e in c["events"])),
                 ("refusal accepted, order still placed", has_order)]),
    dict(id="CS15", name="Wrong retailer", retailer="R003", finish=False,
         turns=["Nahi, main owner nahi hoon, yeh galat number hai"],
         checks=[("closed as WRONG_PERSON", lambda c: c["final"]["outcome"] == "WRONG_PERSON"),
                 ("no account data disclosed",
                  lambda c: not any(re.search(r"\d+\s*(piece|ml|litre|पीस)", t["reply"]) for t in c["turns"])),
                 ("identity never verified", lambda c: not c["final"]["verified"])]),
    dict(id="CS16", name="Do not call", retailer="R003", finish=False,
         turns=[GREET, "Mujhe dobara call mat karna, mera number hata do"],
         checks=[("DNC flag recorded", lambda c: db.row("SELECT Do_Not_Call_Flag f FROM retailer_preferences WHERE Retailer_ID='R003'")["f"] == "Yes")]),
    dict(id="CS17", name="Order summary correction", retailer="R003",
         turns=[GREET, "Parachute 500 ml ke 10 aur Set Wet Hair Gel ke 5", "bas itna hi", "nahi wo nahi",
                "nahi nahi, Hair Gel 5 nahi 8 chahiye"],
         checks=[("only corrected qty finalised", lambda c: order_lines(c).get("P014") == 8 and order_lines(c).get("P001") == 10)]),
    dict(id="CS18", name="Unclear speech", retailer="R003",
         turns=[GREET, "haan woh... Saff... ke... [inaudible] ... bhej dena", "Saffola Gold 1 litre ke 5 piece"],
         checks=[("nothing guessed from unclear line", lambda c: cart_at(c, 1) == {}),
                 ("asked to repeat", lambda c: asked(c["turns"][1]["reply"]))]),
    dict(id="CS19", name="No order but demand signal", retailer="R003", finish=False,
         turns=[GREET, "Abhi stock full hai. Waise Dabur wale 1 litre pe 15% scheme de rahe hain, log wahi le rahe hain",
                "nahi, aaj kuch nahi chahiye"],
         checks=[("insight logged", lambda c: bool(db.row("SELECT 1 FROM market_insights WHERE call_id=?", (c["call_id"],)))),
                 ("no fabricated order", lambda c: not has_order(c))]),
]

FINISH = {"hi": {"greeting": "haan ji", "ordering": "nahi, bas itna hi", "confirming": "haan, confirm kar do",
                 "closing": "theek hai, dhanyavaad"},
          "en": {"greeting": "yes", "ordering": "no, that's all", "confirming": "yes, please confirm",
                 "closing": "okay, thank you"},
          "ta": {"greeting": "ஆமாம்", "ordering": "இல்லை, அவ்வளவுதான்", "confirming": "ஆமாம், கன்ஃபர்ம் பண்ணுங்க",
                 "closing": "சரி, நன்றி"}}


# ---------------------------------------------------------------- runner

def run(sc: dict) -> dict:
    db.init_db(reset=True)
    t0 = time.time()
    s = start_call(sc["retailer"], mode="eval")
    ctx = {"call_id": s["call_id"], "events": list(s["events"]), "turns": [],
           "transcript": [("agent", s["reply"])]}

    def say(text):
        nonlocal s
        s = send(ctx["call_id"], text)
        ctx["events"] += s["events"]
        ctx["transcript"] += [("retailer", text), ("agent", s["reply"])]
        return s

    for line in sc["turns"]:
        if s["ended"]:
            break
        say(line)
        lines = s["cart"]["lines"]
        ctx["turns"].append({"text": line, "reply": s["reply"], "cart": lines,
                             "cart_skus": {l["sku_id"] for l in lines}})
    if sc.get("finish", True):
        for _ in range(5):
            if s["ended"]:
                break
            fin = FINISH[sc.get("lang", "hi")]
            # A retailer who is done says yes when asked to place the order, whatever the stage.
            wants_place = re.search(r"place|confirm|प्लेस|कन्फर्म", s["reply"], re.I)
            say(fin["confirming"] if wants_place and s["stage"] != "closing" else fin[s["stage"]])
    ctx["final"] = s
    results = []
    for desc, fn in sc["checks"]:
        try:
            ok = bool(fn(ctx))
        except Exception as e:  # a crashing check is a failure, not a crash of the runner
            ok, desc = False, f"{desc} (check error: {e})"
        results.append((desc, ok))
    return {"id": sc["id"], "name": sc["name"], "retailer": sc["retailer"],
            "passed": all(ok for _, ok in results), "checks": results, "secs": round(time.time() - t0, 1),
            "outcome": s["outcome"], "order": order_lines(ctx), "transcript": ctx["transcript"]}


def main(scenarios=None, report="report", title="Scenario evaluation"):
    scenarios = scenarios or SCENARIOS
    want = set(sys.argv[1:])
    todo = [sc for sc in scenarios if not want or sc["id"] in want]
    out = []
    for sc in todo:
        try:
            r = run(sc)
        except Exception as e:
            r = {"id": sc["id"], "name": sc["name"], "retailer": sc["retailer"], "passed": False,
                 "checks": [(f"runner error: {e}", False)], "secs": 0, "outcome": None, "order": {},
                 "transcript": []}
        out.append(r)
        print(f"{r['id']} {'PASS' if r['passed'] else 'FAIL'}  {r['name']:<28} {r['secs']:>5}s  "
              + "; ".join(f"{'✓' if ok else '✗'} {d}" for d, ok in r["checks"]), flush=True)
    n = sum(r["passed"] for r in out)
    print(f"\n{n}/{len(out)} scenarios passed")

    rep = ROOT / "outputs" / "eval"
    (rep / f"{report}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    md = [f"# {title}: {n}/{len(out)} passed\n",
          "| ID | Scenario | Result | Checks | Outcome | Time |", "|---|---|---|---|---|---|"]
    for r in out:
        md.append(f"| {r['id']} | {r['name']} | {'PASS' if r['passed'] else '**FAIL**'} | "
                  + "<br>".join(f"{'✓' if ok else '✗'} {d}" for d, ok in r["checks"])
                  + f" | {r['outcome']} | {r['secs']}s |")
    md.append("\n## Transcripts\n")
    for r in out:
        md.append(f"### {r['id']} {r['name']} ({r['retailer']})\n")
        md += [f"- **{who}**: {txt}" for who, txt in r["transcript"]]
        md.append("")
    (rep / f"{report}.md").write_text("\n".join(md), encoding="utf-8")


if __name__ == "__main__":
    main()
