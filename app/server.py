"""Flask web server: serves the UI and a small JSON API.

    python -m app.server      ->  http://127.0.0.1:5000
"""
import logging
import warnings

from flask import Flask, jsonify, request, send_from_directory

from . import db
from .config import DB_PATH, ROOT
from .session import CallError, send, start_call, transcript

warnings.filterwarnings("ignore")
logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(name)s %(message)s")
logging.getLogger("agent").setLevel(logging.INFO)

app = Flask(__name__, static_folder=str(ROOT / "static"), static_url_path="/static")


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
