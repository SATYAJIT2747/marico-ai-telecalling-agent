"""Terminal chat with the agent.  Usage:  python -m app.cli R003  [--debug]"""
import sys

from . import db
from .config import DB_PATH
from .session import CallError, send, start_call


def main():
    if not DB_PATH.exists():
        db.init_db()
    rid = sys.argv[1] if len(sys.argv) > 1 else "R003"
    debug = "--debug" in sys.argv
    try:
        out = start_call(rid)
    except CallError as e:
        print("✖", e)
        return
    r = out["retailer"]
    print(f"📞 Calling {r['name']} ({r['id']}, {r['city']}, {r['language']}) — type 'quit' to hang up\n")
    while True:
        if debug:
            for e in out["events"]:
                print("   ·", e)
        print(f"🤖 Agent: {out['reply']}\n")
        if out["ended"]:
            print(f"— Call ended: {out['outcome']}")
            if out["order"]:
                print("📦 Order:", out["order"]["order_id"], "₹", out["order"]["total_order_value_inr"])
            break
        msg = input("🧑 Retailer: ").strip()
        if msg.lower() in {"quit", "exit"}:
            break
        if msg:
            out = send(out["call_id"], msg)


if __name__ == "__main__":
    main()
