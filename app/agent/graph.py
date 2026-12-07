"""LangGraph call agent.

    START -> agent -(tool calls?)-> tools -> agent ... -> END (reply ready for the retailer)

One compiled graph serves every call; each call is a separate thread (thread_id =
call_id) in the checkpointer, and call_id is injected into tools from state.
"""
import logging
import time
from typing import Annotated, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage
from langchain_core.rate_limiters import InMemoryRateLimiter
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode, tools_condition

from .. import db
from ..config import LLM_TIMEOUT_S, MODEL_CHAIN, PROVIDER_RPM, TEMPERATURE
from .intents import detect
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
RATE_LIMITERS = {p: InMemoryRateLimiter(requests_per_second=rpm / 60, check_every_n_seconds=0.1,
                                        max_bucket_size=3)
                 for p, rpm in PROVIDER_RPM.items()}


def _llm(spec: str):
    """spec = 'provider:model'. No client-side retries: on 429/503 we fail over to the
    next model in the chain instead of waiting."""
    provider, model = spec.split(":", 1)
    if provider == "groq":
        # max_tokens matters on Groq: the per-minute token budget counts input + RESERVED output,
        # so an uncapped request can blow the 8k/min budget on its own. Replies are 1-2 sentences.
        extra = {"reasoning_effort": "low"} if "gpt-oss" in model else {}
        return ChatGroq(model=model, temperature=TEMPERATURE, max_retries=0, max_tokens=700,
                        timeout=LLM_TIMEOUT_S, rate_limiter=RATE_LIMITERS["groq"], **extra)
    return ChatGoogleGenerativeAI(model=model, max_retries=0, timeout=LLM_TIMEOUT_S,
                                  rate_limiter=RATE_LIMITERS["google"])


KEEP_TURNS = 4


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
    llms = [_llm(m) for m in MODEL_CHAIN]
    chains = {}
    for st, tools in STAGE_TOOLS.items():
        bound = [m.bind_tools(tools) for m in llms]
        chains[st] = bound[0].with_fallbacks(bound[1:]) if len(bound) > 1 else bound[0]
    plain = llms[0].with_fallbacks(llms[1:]) if len(llms) > 1 else llms[0]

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
        try:
            try:
                resp = chain.invoke([system] + recent)
            except Exception as e:
                # All models rate-limited: per-minute budgets refill within seconds, so one short
                # wait + retry beats telling the retailer "line unclear".
                if "429" not in str(e) and "rate limit" not in str(e).lower():
                    raise
                log.warning("[%s] all models rate-limited, retrying in 4s", state["call_id"])
                time.sleep(4)
                resp = chain.invoke([system] + recent)
        except Exception as e:  # every model failed: degrade gracefully, never crash a live call
            log.warning("[%s] all LLMs failed after %.1fs: %s", state["call_id"], time.time() - t,
                        str(e)[:120])
            lang = (db.row("""SELECT m.Preferred_Language l FROM calls c JOIN retailer_master m
                              ON m.Retailer_ID = c.retailer_id WHERE c.call_id = ?""",
                           (state["call_id"],)) or {}).get("l")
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
