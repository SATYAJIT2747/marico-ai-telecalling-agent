"""Flask web server: serves the UI and a small JSON API.

    python -m app.server      ->  http://127.0.0.1:5000
"""
import logging
import warnings

import threading

from flask import Flask, Response, jsonify, request, send_from_directory

from . import db, planner, voice, workers
from .services import outcomes
from .config import DB_PATH, ROOT
from .session import CallError, send, start_call, transcript

warnings.filterwarnings("ignore")
logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(name)s %(message)s")
logging.getLogger("agent").setLevel(logging.INFO)

app = Flask(__name__, static_folder=str(ROOT / "static"), static_url_path="/static")
CAMPAIGN_LOG: list[str] = []


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/retailers")
def retailers():
    return jsonify(db.rows(
        """SELECT m.Retailer_ID id, m.Retailer_Name name, m.City city, m.Preferred_Language language,
                  m.Retailer_Segment segment, m.Distributor_ID distributor,
                  p.Preferred_Calling_Window window, p.Do_Not_Call_Flag dnc
           FROM retailer_master m JOIN retailer_preferences p USING (Retailer_ID)
           ORDER BY m.Retailer_ID"""))


@app.post("/api/calls")
def new_call():
    body = request.get_json(force=True)
    try:
        return jsonify(start_call(body["retailer_id"], mode=body.get("mode", "web")))
    except CallError as e:
        return jsonify({"error": str(e)}), 400


@app.post("/api/calls/<call_id>/message")
def message(call_id):
    text = (request.get_json(force=True).get("text") or "").strip()
    if not text:
        return jsonify({"error": "empty message"}), 400
    try:
        return jsonify(send(call_id, text))
    except CallError as e:
        return jsonify({"error": str(e)}), 400


@app.post("/api/calls/<call_id>/hangup")
def hangup(call_id):
    """Agent-side hang-up from the UI (e.g. switching retailer). Keeps memory consistent:
    an order already placed stays ORDER_PLACED, otherwise the call is logged as NO_ORDER."""
    call = db.row("SELECT ended_at FROM calls WHERE call_id = ?", (call_id,))
    if not call:
        return jsonify({"error": "Unknown call"}), 404
    if not call["ended_at"]:
        has_order = db.row("SELECT 1 FROM orders WHERE call_id = ?", (call_id,))
        outcomes.end_call(call_id, "ORDER_PLACED" if has_order else "NO_ORDER",
                          "Call disconnected before completion." if not has_order else "Order placed.")
    return jsonify({"ok": True})


@app.get("/api/calls/<call_id>/transcript")
def get_transcript(call_id):
    return jsonify(transcript(call_id))


@app.get("/api/dashboard")
def dashboard():
    q = lambda sql: db.rows(sql)  # noqa: E731
    return jsonify({
        "orders": q("""SELECT o.order_id, o.retailer_id, m.Retailer_Name name, o.total_value_inr total,
                              o.created_at FROM orders o JOIN retailer_master m ON m.Retailer_ID = o.retailer_id
                       ORDER BY o.created_at DESC LIMIT 20"""),
        "callbacks": q("SELECT retailer_id, requested_time, reason, created_at FROM callbacks ORDER BY id DESC LIMIT 20"),
        "escalations": q("SELECT retailer_id, category, details, created_at FROM escalations ORDER BY id DESC LIMIT 20"),
        "insights": q("SELECT retailer_id, insight, created_at FROM market_insights ORDER BY id DESC LIMIT 20"),
        "calls": q("""SELECT outcome, COUNT(*) n FROM calls WHERE outcome IS NOT NULL GROUP BY outcome"""),
    })


@app.post("/api/tts")
def tts():
    body = request.get_json(force=True)
    text = (body.get("text") or "").strip()[:600]
    if not text:
        return jsonify({"error": "empty"}), 400
    try:
        return Response(voice.tts(text, body.get("language")), mimetype="audio/mpeg")
    except Exception as e:
        return jsonify({"error": f"tts failed: {e}"}), 502


@app.post("/api/stt")
def stt():
    f = request.files.get("audio")
    if not f:
        return jsonify({"error": "no audio"}), 400
    data = f.read()
    if len(data) < 2000:
        return jsonify({"text": ""})
    try:
        return jsonify({"text": voice.stt(data, f.filename or "speech.webm", request.form.get("language"))})
    except Exception as e:
        return jsonify({"error": f"speech recognition failed: {str(e)[:200]}"}), 502


@app.post("/api/campaign/plan")
def campaign_plan():
    plan = planner.plan_day()
    return jsonify({"queued": plan["queued"], "skipped": plan["skipped"]})


@app.get("/api/campaign")
def campaign_state():
    return jsonify({"running": workers.is_running(), "queue": planner.queue(),
                    "log": CAMPAIGN_LOG[-40:]})


@app.post("/api/campaign/run")
def campaign_run():
    body = request.get_json(force=True) or {}
    if workers.is_running():
        return jsonify({"error": "campaign already running"}), 409
    n, m = int(body.get("workers", 3)), int(body.get("max_calls", 6))
    threading.Thread(target=workers.run_campaign, args=(n, m, CAMPAIGN_LOG.append), daemon=True).start()
    return jsonify({"ok": True, "workers": n, "max_calls": m})


@app.post("/api/reset")
def reset():
    db.init_db(reset=True)
    return jsonify({"ok": True})


def main():
    if not DB_PATH.exists():
        db.init_db()
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)


if __name__ == "__main__":
    main()
