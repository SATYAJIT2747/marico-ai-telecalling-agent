"""Call workers: N parallel workers drain the planner's queue.

    python -m app.workers --workers 3 --max-calls 6

Each worker atomically CLAIMS the highest-priority PENDING row, runs one full call through
the same agent (session.start_call / send), and writes the result back. Workers share one
compiled LangGraph (each call is its own thread_id) and one per-provider rate limiter.

Since there's no telephony in the prototype, the person on the other end is a rule-based
SIMULATED RETAILER with a persona (interested / busy / not interested / no answer /
complaint). It costs no LLM tokens, so the free-tier budget goes to the agent.
Production: the same worker loop, with the telephony session (SIP/WebRTC + STT/TTS)
in place of the simulator, and Redis/SQS in place of the SQLite queue.
"""
import argparse
import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from . import db
from .session import CallError, send, start_call

MAX_ATTEMPTS = 3
PERSONAS = ["interested"] * 6 + ["busy", "not_interested", "no_answer", "complaint"]

SCRIPTS = {  # per persona: reply by the agent's current stage
    "interested": {"greeting": ["हाँ जी, बोलिए"], "ordering": ["हाँ, पिछली बार जितना ही भेज दो", "नहीं, बस इतना ही", "नहीं, वो नहीं चाहिए"],
                   "confirming": ["हाँ, confirm कर दो"], "closing": ["ठीक है, धन्यवाद"]},
    "busy": {"greeting": ["अभी बहुत busy हूँ, शाम 6 बजे के बाद call करना"]},
    "not_interested": {"greeting": ["हाँ जी"], "ordering": ["नहीं भाई, अभी कुछ नहीं चाहिए, stock full है"]},
    "complaint": {"greeting": ["हाँ जी, बोलिए"],
                  "ordering": ["पिछला order कम आया था, 5 piece कम थे, पहले वो देखो", "आज कुछ नहीं, पहले complaint देखो"]},
}


def persona_for(retailer_id: str) -> str:
    h = int(hashlib.md5(retailer_id.encode()).hexdigest(), 16)
    return PERSONAS[h % len(PERSONAS)]


def simulate_call(retailer_id: str, persona: str, max_turns: int = 10) -> dict:
    s = start_call(retailer_id, mode="campaign")
    used: dict[str, int] = {}
    for _ in range(max_turns):
        if s["ended"]:
            break
        lines = SCRIPTS[persona].get(s["stage"]) or ["ठीक है, धन्यवाद"]
        i = used.get(s["stage"], 0)
        used[s["stage"]] = i + 1
        s = send(s["call_id"], lines[min(i, len(lines) - 1)])
    return s


def claim() -> dict | None:
    """Atomic claim: no two workers can take the same row."""
    with db.write_lock:
        r = db.row("SELECT id, retailer_id, attempts FROM call_queue WHERE status IN ('PENDING','RETRY') "
                   "ORDER BY priority DESC, id LIMIT 1")
        if not r:
            return None
        db.execute("UPDATE call_queue SET status='IN_PROGRESS', attempts=attempts+1, updated_at=? WHERE id=?",
                   (datetime.now().isoformat(timespec="seconds"), r["id"]))
        return r


def _finish(qid: int, status: str, call_id: str | None = None):
    db.execute("UPDATE call_queue SET status=?, call_id=COALESCE(?, call_id), updated_at=? WHERE id=?",
               (status, call_id, datetime.now().isoformat(timespec="seconds"), qid))


def work_one(job: dict, log=print) -> None:
    rid, persona = job["retailer_id"], persona_for(job["retailer_id"])
    t = time.time()
    if persona == "no_answer":  # retry policy: back to the queue, give up after MAX_ATTEMPTS
        _finish(job["id"], "RETRY" if job["attempts"] + 1 < MAX_ATTEMPTS else "FAILED_NO_ANSWER")
        log(f"[{threading.current_thread().name}] {rid} no answer (attempt {job['attempts'] + 1})")
        return
    try:
        s = simulate_call(rid, persona)
        _finish(job["id"], "DONE" if s["ended"] else "INCOMPLETE", s["call_id"])
        log(f"[{threading.current_thread().name}] {rid} {persona:<14} -> {s['outcome']} "
            f"Rs{(s['order'] or {}).get('total_order_value_inr', 0):.0f} in {time.time() - t:.0f}s")
    except CallError as e:  # e.g. became DNC since planning
        _finish(job["id"], "SKIPPED")
        log(f"{rid} skipped: {e}")
    except Exception as e:
        _finish(job["id"], "ERROR")
        log(f"{rid} error: {e}")


_running = threading.Event()


def run_campaign(workers: int = 3, max_calls: int = 6, log=print) -> dict:
    """Drain up to max_calls queue items with `workers` parallel workers."""
    if _running.is_set():
        return {"ok": False, "error": "campaign already running"}
    _running.set()
    budget = {"left": max_calls}
    lock = threading.Lock()

    def worker():
        while True:
            with lock:
                if budget["left"] <= 0:
                    return
                budget["left"] -= 1
            job = claim()
            if not job:
                return
            work_one(job, log)

    t = time.time()
    try:
        with ThreadPoolExecutor(workers, thread_name_prefix="worker") as pool:
            for _ in range(workers):
                pool.submit(worker)
    finally:
        _running.clear()
    return {"ok": True, "secs": round(time.time() - t, 1)}


def is_running() -> bool:
    return _running.is_set()


if __name__ == "__main__":
    import logging
    import warnings
    warnings.filterwarnings("ignore")
    logging.basicConfig(level=logging.WARNING)
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--max-calls", type=int, default=6)
    a = ap.parse_args()
    from .planner import plan_day
    if not db.row("SELECT 1 FROM call_queue WHERE status IN ('PENDING','RETRY')"):
        print("Queue empty: planning today's calls...", plan_day()["queued"], "queued")
    print(run_campaign(a.workers, a.max_calls))
