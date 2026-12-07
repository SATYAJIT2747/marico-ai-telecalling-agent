"""LangGraph call agent.

    START -> agent -(tool calls?)-> tools -> agent ... -> END (reply ready for the retailer)

One compiled graph serves every call; each call is a separate thread (thread_id =
call_id) in the checkpointer, and call_id is injected into tools from state.
"""
import logging
import re
import time
from typing import Annotated, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.rate_limiters import InMemoryRateLimiter
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode, tools_condition

from .. import db
from ..config import API_KEYS, LLM_TIMEOUT_S, MODEL_CHAIN, PROVIDER_RPM, TEMPERATURE
from ..services import catalog, orders
from .intents import detect
from .verify import NOTED_RX, TOTAL_RX, claims_unsaved, first_question, mentioned_families, order_quantities
from .prompts import build_system_prompt
from .router import STAGE_TOOLS, stage
from .tools import ALL_TOOLS

log = logging.getLogger("agent")
logging.getLogger("langchain_google_genai").setLevel(logging.ERROR)


class CallState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    call_id: str


# One token-bucket limiter per provider for the whole process: every call and every
# parallel worker shares the same request budget. Production: a distributed limiter (Redis).
# One limiter per (provider, key): each free key has its own request budget.
RATE_LIMITERS = {(p, i): InMemoryRateLimiter(requests_per_second=rpm / 60, check_every_n_seconds=0.1,
                                             max_bucket_size=3)
                 for p, rpm in PROVIDER_RPM.items() for i in range(max(1, len(API_KEYS[p])))}


def _llm(spec: str, key_idx: int = 0):
    """spec = 'provider:model'. No client-side retries: the failover loop decides whether
    to wait (short per-minute reset) or move to the next model/key."""
    provider, model = spec.split(":", 1)
    keys = API_KEYS[provider]
    key = keys[key_idx] if keys else None
    limiter = RATE_LIMITERS[(provider, key_idx)]
    if provider == "groq":
        # max_tokens matters on Groq: the per-minute token budget counts input + RESERVED output,
        # so an uncapped request can blow the 8k/min budget on its own. Replies are 1-2 sentences.
        extra = {"reasoning_effort": "low"} if "gpt-oss" in model else {}
        return ChatGroq(model=model, temperature=TEMPERATURE, max_retries=0, max_tokens=700,
                        timeout=LLM_TIMEOUT_S, rate_limiter=limiter, api_key=key, **extra)
    return ChatGoogleGenerativeAI(model=model, max_retries=0, timeout=LLM_TIMEOUT_S,
                                  rate_limiter=limiter, google_api_key=key)


KEEP_TURNS = 6
# Models that reliably CALL TOOLS. A model that only *talks* about saving an order is worse
# than a short wait (qwen said "noted" for 10 items and saved none), so it is greeting-only.
NO_TOOL_MODELS = ("qwen",)


def _retry_after(err: Exception) -> float | None:
    """Groq 429s say 'Please try again in 1.23s' (or '2m3.4s')."""
    m = re.search(r"try again in (?:(\d+)m)?([\d.]+)s", str(err))
    if not m:
        return None
    return int(m.group(1) or 0) * 60 + float(m.group(2))


def invoke_with_failover(models: list, msgs: list, call_id: str, max_wait: float = 7.0):
    """Try each model in order. On a per-minute rate limit with a short reset, WAIT and retry
    the same (better) model once instead of dropping to a weaker one."""
    last = None
    for name, m in models:
        for attempt in range(2):
            try:
                return m.invoke(msgs)
            except Exception as e:  # noqa: BLE001
                last = e
                wait = _retry_after(e)
                if attempt == 0 and wait is not None and wait <= max_wait:
                    log.info("[%s] %s rate-limited, waiting %.1fs", call_id, name, wait)
                    time.sleep(wait + 0.3)
                    continue
                break
    raise last




def recent_turns(messages: list, keep: int = KEEP_TURNS) -> list:
    """Short-term memory window: only the last `keep` retailer turns (and everything after
    them) go to the LLM. Safe because the order, identity and outcomes live in the DB and
    are re-injected into the system prompt every turn. Cutting at a HumanMessage keeps
    tool calls and their results paired. Keeps tokens per call flat in long calls."""
    humans = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    return messages[humans[-keep]:] if len(humans) > keep else messages


LINE_UNCLEAR = {
    "Hindi": "माफ़ कीजिए जी, लाइन थोड़ी साफ़ नहीं है। क्या आप एक बार फिर से बोल सकते हैं?",
    "default": "Sorry, the line is not very clear. Could you please say that again?",
}


def build_graph():
    # Multi-provider failover: Groq (fast) -> Groq small -> Gemini (overflow) ...
    # One pre-bound chain per call stage, each exposing only that stage's tools.
    # Expand the chain over all keys: model A on key1, key2, ... then model B on key1, key2 ...
    specs, llms = [], {}
    for sp in dict.fromkeys(MODEL_CHAIN):
        n = max(1, len(API_KEYS[sp.split(":", 1)[0]]))
        for i in range(n):
            name = sp if n == 1 else f"{sp}#key{i + 1}"
            specs.append(name)
            llms[name] = _llm(sp, i)
    tool_specs = [sp for sp in specs if not any(x in sp for x in NO_TOOL_MODELS)]
    chains = {st: [(sp, llms[sp].bind_tools(tools)) for sp in tool_specs]
              for st, tools in STAGE_TOOLS.items()}

    def _forced(model, tools):
        try:  # correction pass: the model MUST call a tool (it cannot just talk again)
            return model.bind_tools(tools, tool_choice="required" if "groq" in str(type(model)).lower() else "any")
        except Exception:  # noqa: BLE001
            return model.bind_tools(tools)
    forced = {st: [(sp, _forced(llms[sp], tools)) for sp in tool_specs]
              for st, tools in STAGE_TOOLS.items()}
    plain = [(sp, llms[sp]) for sp in specs]

    def agent(state: CallState):
        st = stage(state["call_id"])
        # Opening turn (only the call-connected "Hello?" so far): no tools at all, just greet.
        opening = sum(isinstance(m, HumanMessage) for m in state["messages"]) == 1
        prompt = build_system_prompt(state["call_id"], st)
        last = next((m for m in reversed(state["messages"]) if isinstance(m, HumanMessage)), None)
        hints = detect(last.content if last and isinstance(last.content, str) else "") if not opening else []
        if hints:  # appended LAST so the cacheable prompt prefix is unchanged
            prompt += "\nTURN HINTS (from the retailer's latest message):\n" + "\n".join(
                f"- {h}" for _, h in hints)
        system = SystemMessage(prompt)
        t = time.time()
        chain = plain if opening else chains[st]
        recent = recent_turns(state["messages"])
        cid = state["call_id"]
        try:
            try:
                resp = invoke_with_failover(chain, [system] + recent, cid)
            except Exception as e:
                if "429" not in str(e) and "rate limit" not in str(e).lower():
                    raise
                log.warning("[%s] all models rate-limited, retrying in 4s", cid)
                time.sleep(4)
                resp = invoke_with_failover(chain, [system] + recent, cid)

            # Verifier (code): reject a reply that claims an action no tool performed this turn.
            if not opening and not resp.tool_calls and st in ("ordering", "confirming"):
                hi = max(i for i, m in enumerate(state["messages"]) if isinstance(m, HumanMessage))
                done = {m.name for m in state["messages"][hi:] if isinstance(m, ToolMessage)}
                text = resp.content if isinstance(resp.content, str) else str(resp.content)
                fix = None
                missing = claims_unsaved(text, {l["sku_id"] for l in orders.cart(cid)["lines"]})
                asked_n = order_quantities(state["messages"][hi].content
                                           if isinstance(state["messages"][hi].content, str) else "")
                tried_n = sum(1 for m in state["messages"][hi:]
                              if isinstance(m, ToolMessage) and m.name in ("set_order_item", "check_stock"))
                if asked_n > tried_n:
                    missing = missing or ["one of the items"]
                    fix = (f"CORRECTION: the retailer's last message gave {asked_n} quantities but you handled "
                           f"only {tried_n}. Call set_order_item for EACH item they asked for (use the product "
                           "discussed in the recent conversation for '500 ml wala', '1 litre wala'), or ask "
                           "about the one that is unclear. Do not drop any.")
                elif missing:
                    fix = (f"CORRECTION: you said {', '.join(missing)} was noted/added, but it is NOT in "
                           "CURRENT ORDER (the database is the truth). If the retailer asked for it with a "
                           "clear pack and quantity, call set_order_item for it now; if pack or quantity is "
                           "unclear, ask. Never claim an item is noted unless set_order_item returned ok.")
                elif NOTED_RX.search(text) and "set_order_item" not in done:
                    fix = ("CORRECTION: you said items were noted/added but you did NOT call set_order_item, "
                           "so NOTHING was saved. Call set_order_item now for every item and quantity the "
                           "retailer clearly asked for (one call per SKU). If a pack size or quantity is "
                           "unclear, ask instead.")
                elif st == "ordering" and TOTAL_RX.search(text) and not done & {"get_order_summary", "set_order_item"}:
                    fix = ("CORRECTION: never calculate or state totals yourself. Call get_order_summary "
                           "and read back from its result.")
                if fix:
                    log.warning("[%s] verifier rejected reply (%s)", cid, fix[:40])
                    # name the concrete candidates from the recent conversation ("1 litre wala" -> P003)
                    window = " ".join(m.content for m in recent if isinstance(m, (AIMessage, HumanMessage))
                                      and isinstance(m.content, str))
                    cands = sorted({sku for _, skus in mentioned_families(window) for sku in skus})
                    if cands:
                        fix += " Recently discussed products: " + "; ".join(
                            f"{c} {catalog.label(catalog.get_product(c))}" for c in cands[:8]) + "."
                    resp = invoke_with_failover(forced[st], [SystemMessage(prompt + "\n" + fix)] + recent, cid)
            # One question per turn, enforced: also drops any retailer answer the model invents.
            if not resp.tool_calls and isinstance(resp.content, str):
                cut = first_question(resp.content)
                if cut != resp.content:
                    resp = resp.model_copy(update={"content": cut})
        except Exception as e:  # every model failed: degrade gracefully, never crash a live call
            log.warning("[%s] all LLMs failed after %.1fs: %s", cid, time.time() - t, str(e)[:120])
            lang = (db.row("""SELECT m.Preferred_Language l FROM calls c JOIN retailer_master m
                              ON m.Retailer_ID = c.retailer_id WHERE c.call_id = ?""",
                           (cid,)) or {}).get("l")
            return {"messages": [AIMessage(LINE_UNCLEAR.get(lang, LINE_UNCLEAR["default"]))]}
        model = (resp.response_metadata or {}).get("model_name", "?")
        log.info("[%s] %-10s LLM %s %.1fs tools=%s intents=%s", state["call_id"], st, model,
                 time.time() - t, [tc["name"] for tc in resp.tool_calls or []], [n for n, _ in hints])
        return {"messages": [resp]}

    g = StateGraph(CallState)
    g.add_node("agent", agent)
    g.add_node("tools", ToolNode(ALL_TOOLS))
    g.add_edge(START, "agent")
    g.add_conditional_edges("agent", tools_condition, {"tools": "tools", END: END})
    g.add_edge("tools", "agent")
    return g.compile(checkpointer=InMemorySaver())


_GRAPH = None


def get_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_graph()
    return _GRAPH
