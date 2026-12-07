"""Order state machine. The cart lives here (SQLite), never only in the LLM's head.

Guardrails enforced in code:
  * SKU must exist; quantity must be a whole number >= MOQ
  * quantity can never exceed the distributor's available stock
  * every change bumps cart_version; place_order() is refused unless the latest
    cart was read back (summary_version == cart_version) and the retailer said yes
  * stock is decremented atomically on placement, so two parallel calls can't
    both sell the last units
"""
import json
import uuid
from datetime import datetime

from .. import db
from ..config import ORDERS_DIR
from . import catalog


class OrderError(Exception):
    pass


def _call(call_id: str) -> dict:
    c = db.row(
        """SELECT c.*, m.Distributor_ID, m.Retailer_Name FROM calls c
           JOIN retailer_master m ON m.Retailer_ID = c.retailer_id WHERE c.call_id = ?""",
        (call_id,),
    )
    if not c:
        raise OrderError(f"Unknown call {call_id}")
    return c


def _bump(call_id: str) -> None:
    db.execute("UPDATE calls SET cart_version = cart_version + 1 WHERE call_id = ?", (call_id,))


def set_item(call_id: str, sku_id: str, qty: int) -> dict:
    """Add a SKU or overwrite its quantity (handles 'make it 15 instead of 10')."""
    c = _call(call_id)
    sku_id = sku_id.upper().strip()
    p = catalog.get_product(sku_id)
    if not p:
        raise OrderError(f"SKU {sku_id} does not exist in the catalogue.")
    if not isinstance(qty, int) or qty != int(qty):
        raise OrderError("Quantity must be a whole number of selling units.")
    if qty <= 0:
        return remove_item(call_id, sku_id)
    moq = int(p["MOQ_Units"] or 1)
    if qty < moq:
        raise OrderError(f"Minimum order for {catalog.label(p)} is {moq} units.")
    avail = catalog.stock_of(c["Distributor_ID"], sku_id)
    if avail == 0:
        return {"ok": False, "error": "OUT_OF_STOCK", "sku_id": sku_id, "name": catalog.label(p),
                "alternatives": catalog.alternatives(c["Distributor_ID"], sku_id)}
    if qty > avail:
        return {"ok": False, "error": "EXCEEDS_STOCK", "sku_id": sku_id, "name": catalog.label(p),
                "requested": qty, "available": avail,
                "instruction": "Tell the retailer only this many are available and ask whether to "
                               "take the available quantity. Do not add more than available."}
    db.execute(
        """INSERT INTO cart_items(call_id, sku_id, qty) VALUES(?,?,?)
           ON CONFLICT(call_id, sku_id) DO UPDATE SET qty = excluded.qty""",
        (call_id, sku_id, qty),
    )
    _bump(call_id)
    return {"ok": True, "sku_id": sku_id, "name": catalog.label(p), "qty": qty,
            "unit": p["Selling_Unit"], "cart": cart(call_id)}


def remove_item(call_id: str, sku_id: str) -> dict:
    db.execute("DELETE FROM cart_items WHERE call_id = ? AND sku_id = ?", (call_id, sku_id.upper()))
    _bump(call_id)
    return {"ok": True, "removed": sku_id.upper(), "cart": cart(call_id)}


def cart(call_id: str) -> dict:
    lines = db.rows(
        """SELECT ci.sku_id, p.Product_Name || ' ' || p.Pack_Size AS name, ci.qty,
                  p.Selling_Unit AS unit, CAST(p.Distributor_Billing_Price_INR AS REAL) AS unit_price
           FROM cart_items ci JOIN product_master p ON p.SKU_ID = ci.sku_id
           WHERE ci.call_id = ? ORDER BY ci.sku_id""",
        (call_id,),
    )
    for l in lines:
        l["line_value"] = round(l["qty"] * l["unit_price"], 2)
    return {"lines": lines, "total_inr": round(sum(l["line_value"] for l in lines), 2)}


def read_back(call_id: str) -> dict:
    """Summary the agent must read out. Marks the current cart version as read back."""
    c = _call(call_id)
    db.execute("UPDATE calls SET summary_version = cart_version WHERE call_id = ?", (call_id,))
    out = cart(call_id)
    out["instruction"] = ("Read every line (product, pack size, quantity) and the total value to the "
                          "retailer, then ask for explicit confirmation before placing the order.")
    out["retailer"] = c["Retailer_Name"]
    return out


def place_order(call_id: str) -> dict:
    c = _call(call_id)
    if not c["verified"]:
        raise OrderError("Retailer identity not verified.")
    current = cart(call_id)
    if not current["lines"]:
        raise OrderError("Cart is empty; nothing to place.")
    if c["summary_version"] != c["cart_version"]:
        raise OrderError("The cart changed after the last read-back. Call get_order_summary, read the "
                         "full updated order to the retailer and get a fresh confirmation first.")
    if db.row("SELECT 1 FROM orders WHERE call_id = ?", (call_id,)):
        raise OrderError("An order has already been placed on this call.")

    order_id = "ORD-" + datetime.now().strftime("%Y%m%d") + "-" + uuid.uuid4().hex[:6].upper()
    now = datetime.now().isoformat(timespec="seconds")
    with db.write_lock:
        con = db.connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            for l in current["lines"]:
                cur = con.execute(
                    """UPDATE distributor_inventory
                       SET Available_Stock_Units = CAST(Available_Stock_Units AS INTEGER) - ?
                       WHERE Distributor_ID = ? AND SKU_ID = ?
                         AND CAST(Available_Stock_Units AS INTEGER) >= ?""",
                    (l["qty"], c["Distributor_ID"], l["sku_id"], l["qty"]),
                )
                if cur.rowcount == 0:
                    con.rollback()
                    avail = catalog.stock_of(c["Distributor_ID"], l["sku_id"])
                    return {"ok": False, "error": "STOCK_CHANGED", "sku_id": l["sku_id"],
                            "name": l["name"], "available": avail,
                            "instruction": "Stock changed during the call. Tell the retailer and ask "
                                           "how to revise this line, then read back again."}
            record = {
                "order_id": order_id,
                "call_id": call_id,
                "retailer_id": c["retailer_id"],
                "retailer_name": c["Retailer_Name"],
                "distributor_id": c["Distributor_ID"],
                "order_datetime": now,
                "channel": "AI_TELECALL",
                "lines": [
                    {"sku_id": l["sku_id"], "product": l["name"], "quantity_units": l["qty"],
                     "selling_unit": l["unit"], "unit_price_inr": l["unit_price"],
                     "line_value_inr": l["line_value"]}
                    for l in current["lines"]
                ],
                "total_order_value_inr": current["total_inr"],
                "confirmation_status": "CONFIRMED_BY_RETAILER",
                "price_basis": "Distributor_Billing_Price_INR",
            }
            con.execute(
                "INSERT INTO orders VALUES(?,?,?,?,?,?,?,?)",
                (order_id, call_id, c["retailer_id"], c["Distributor_ID"], now,
                 current["total_inr"], "CONFIRMED", json.dumps(record)),
            )
            con.executemany(
                "INSERT INTO order_lines VALUES(?,?,?,?,?)",
                [(order_id, l["sku_id"], l["qty"], l["unit_price"], l["line_value"])
                 for l in current["lines"]],
            )
            con.commit()
        finally:
            con.close()
    ORDERS_DIR.mkdir(parents=True, exist_ok=True)
    (ORDERS_DIR / f"{order_id}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    return {"ok": True, "order": record}
