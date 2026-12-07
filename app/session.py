"""Call session API used by the CLI, the web server, the simulator and the test runner.

    start_call(retailer_id) -> {call_id, reply, ...}
    send(call_id, retailer_text) -> {reply, cart, ended, outcome, events}
"""
import json
import re
import uuid
from datetime import datetime

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from . import db
from .agent.graph import get_graph
from .agent.intents import detect
from .agent.router import stage
from .services import orders, outcomes, retailers

GOODBYE = re.compile(r"धन्यवाद|नमस्कार|अलविदा|शुभ दिन|thank|bye|நன்றி|வணக்கம்|ధన్యవాదాలు|ಧನ್ಯವಾದ|આભાર|ধন্যবাদ|നന്ദി", re.I)


def call_verified(call_id: str) -> bool:
    r = db.row("SELECT verified FROM calls WHERE call_id = ?", (call_id,))
    return bool(r and r["verified"])


CALL_CONNECTED = "[Call connected. The retailer has picked up and said: \"Hello?\"]"


class CallError(Exception):
    pass


def _text(msg) -> str:
    c = msg.content
    if isinstance(c, str):
        return c.strip()
    return " ".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in c).strip()


def speakable(text: str) -> str:
    """Spoken-channel hygiene: the LLM sometimes emits markdown; a phone call can't."""
    text = re.split(r"<\||<tool_?call|<function=", text, flags=re.I)[0]  # leaked raw tool-call text, never spoken
    text = re.sub(r"[*_#`]+", "", text)
    text = re.sub(r"^\s*[-•]\s*", "", text, flags=re.M)
    return re.sub(r"\s*\n+\s*", " ", text).strip()


def _state(call_id: str, new_msgs: list) -> dict:
    call = db.row("SELECT * FROM calls WHERE call_id = ?", (call_id,))
    events = []
    for m in new_msgs:
        if isinstance(m, AIMessage):
            for tc in m.tool_calls or []:
                events.append({"tool": tc["name"],
                               "args": {k: v for k, v in tc["args"].items() if k != "call_id"}})
        elif isinstance(m, ToolMessage):
            try:
                res = json.loads(m.content)
            except (TypeError, ValueError):
                res = m.content
            events.append({"result_of": m.name, "result": res})
    order = db.row("SELECT payload FROM orders WHERE call_id = ?", (call_id,))
    return {
        "call_id": call_id,
        "stage": "ended" if call["ended_at"] else stage(call_id),
        "cart": orders.cart(call_id),
        "verified": bool(call["verified"]),
        "ended": call["ended_at"] is not None,
        "outcome": call["outcome"],
        "order": json.loads(order["payload"]) if order else None,
        "events": events,
    }


def _run(call_id: str, text: str) -> dict:
    graph = get_graph()
    cfg = {"configurable": {"thread_id": call_id}, "recursion_limit": 30}
    before = len(graph.get_state(cfg).values.get("messages", [])) if graph.get_state(cfg).values else 0
    result = graph.invoke({"messages": [HumanMessage(text)], "call_id": call_id}, cfg)
    new = result["messages"][before:]
    reply = speakable(next((_text(m) for m in reversed(new) if isinstance(m, AIMessage) and _text(m)), ""))
    # Safety net (code, not LLM): order placed, agent said goodbye without asking anything
    # but forgot end_call -> close the call with the order as outcome.
    call = db.row("SELECT ended_at FROM calls WHERE call_id = ?", (call_id,))
    order = db.row("SELECT order_id, total_value_inr FROM orders WHERE call_id = ?", (call_id,))
    if order and not call["ended_at"] and "?" not in reply:
        outcomes.end_call(call_id, "ORDER_PLACED",
                          f"Order {order['order_id']} placed, Rs{order['total_value_inr']:.0f}")
    # Same net for the other terminal actions: callback booked / do-not-call recorded, the agent
    # said goodbye (no question) but did not call end_call.
    elif not order and not call["ended_at"] and "?" not in reply:
        cb = db.row("SELECT requested_time FROM callbacks WHERE call_id = ?", (call_id,))
        dnc = db.row("SELECT 1 FROM escalations WHERE call_id = ? AND category = 'DO_NOT_CALL'", (call_id,))
        if dnc:
            outcomes.end_call(call_id, "DO_NOT_CALL", "Retailer asked not to be called again.")
        elif cb:
            outcomes.end_call(call_id, "CALLBACK", f"Callback requested for {cb['requested_time']}.")
        elif not call_verified(call_id) and any(n == "WRONG_PERSON" for n, _ in detect(text)):
            # Wrong number / not the owner: apologised but forgot end_call (CS15).
            outcomes.end_call(call_id, "WRONG_PERSON", "Wrong number / not the retailer.")
        elif call_verified(call_id) and not orders.cart(call_id)["lines"] and GOODBYE.search(reply):
            # Polite goodbye with an empty cart, but no end_call (CS09) -> NO_ORDER.
            outcomes.end_call(call_id, "NO_ORDER", "Retailer did not want to order today.")
    out = _state(call_id, new)
    out["reply"] = reply
    return out


def start_call(retailer_id: str, mode: str = "text", allow_dnc: bool = False) -> dict:
    prof = retailers.profile(retailer_id)
    if not prof:
        raise CallError(f"Unknown retailer {retailer_id}")
    if retailers.is_dnc(prof["Retailer_ID"]) and not allow_dnc:
        raise CallError(f"{prof['Retailer_ID']} {prof['Retailer_Name']} is flagged Do-Not-Call; "
                        "the agent will not dial this retailer.")
    call_id = "CALL-" + datetime.now().strftime("%m%d%H%M%S") + "-" + uuid.uuid4().hex[:4]
    db.execute("INSERT INTO calls(call_id, retailer_id, mode, started_at) VALUES(?,?,?,?)",
               (call_id, prof["Retailer_ID"], mode, datetime.now().isoformat(timespec="seconds")))
    out = _run(call_id, CALL_CONNECTED)
    out["retailer"] = {"id": prof["Retailer_ID"], "name": prof["Retailer_Name"], "city": prof["City"],
                       "language": prof["Preferred_Language"], "distributor": prof["Distributor_ID"]}
    return out


def send(call_id: str, text: str) -> dict:
    call = db.row("SELECT ended_at FROM calls WHERE call_id = ?", (call_id,))
    if not call:
        raise CallError("Unknown call")
    if call["ended_at"]:
        raise CallError("This call has ended.")
    return _run(call_id, text)


def transcript(call_id: str) -> list[dict]:
    st = get_graph().get_state({"configurable": {"thread_id": call_id}}).values
    out = []
    for m in st.get("messages", []):
        if isinstance(m, HumanMessage) and m.content != CALL_CONNECTED:
            out.append({"role": "retailer", "text": _text(m)})
        elif isinstance(m, AIMessage) and _text(m):
            out.append({"role": "agent", "text": speakable(_text(m))})
    return out
