"""LangGraph call agent.

    START -> agent -(tool calls?)-> tools -> agent ... -> END (reply ready for the retailer)

One compiled graph serves every call; each call is a separate thread (thread_id =
call_id) in the checkpointer, and call_id is injected into tools from state.
"""
import logging
import time
from typing import Annotated, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, SystemMessage
from langchain_core.rate_limiters import InMemoryRateLimiter
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode, tools_condition

from .. import db
from ..config import FALLBACK_MODELS, LLM_RPM, LLM_TIMEOUT_S, MODEL_NAME, TEMPERATURE
from .prompts import build_system_prompt
from .tools import ALL_TOOLS

log = logging.getLogger("agent")


class CallState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    call_id: str


# One limiter for the whole process: every call and every parallel worker shares the
# same request budget (token bucket). Production: a distributed limiter (e.g. Redis).
RATE_LIMITER = InMemoryRateLimiter(requests_per_second=LLM_RPM / 60, check_every_n_seconds=0.1,
                                   max_bucket_size=3)


def _llm(model: str):
    return ChatGoogleGenerativeAI(model=model, temperature=TEMPERATURE, max_retries=1,
                                  timeout=LLM_TIMEOUT_S, rate_limiter=RATE_LIMITER)


LINE_UNCLEAR = {
    "Hindi": "माफ़ कीजिए जी, लाइन थोड़ी साफ़ नहीं है। क्या आप एक बार फिर से बोल सकते हैं?",
    "default": "Sorry, the line is not very clear. Could you please say that again?",
}


def build_graph():
    primary = _llm(MODEL_NAME).bind_tools(ALL_TOOLS)
    # Chain: primary -> other free models -> primary again (acts as one more retry).
    chain = [_llm(m).bind_tools(ALL_TOOLS) for m in FALLBACK_MODELS + [MODEL_NAME]]
    llm_tools = primary.with_fallbacks(chain)

    def agent(state: CallState):
        system = SystemMessage(build_system_prompt(state["call_id"]))
        t = time.time()
        try:
            resp = llm_tools.invoke([system] + state["messages"])
        except Exception as e:  # every model failed: degrade gracefully, never crash a live call
            log.warning("[%s] all LLMs failed after %.1fs: %s", state["call_id"], time.time() - t,
                        str(e)[:120])
            lang = (db.row("""SELECT m.Preferred_Language l FROM calls c JOIN retailer_master m
                              ON m.Retailer_ID = c.retailer_id WHERE c.call_id = ?""",
                           (state["call_id"],)) or {}).get("l")
            return {"messages": [AIMessage(LINE_UNCLEAR.get(lang, LINE_UNCLEAR["default"]))]}
        model = (resp.response_metadata or {}).get("model_name", "?")
        log.info("[%s] LLM %s %.1fs tools=%s", state["call_id"], model, time.time() - t,
                 [tc["name"] for tc in resp.tool_calls or []])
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
