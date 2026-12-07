"""Data layer: loads the Excel workbook into SQLite and creates operational tables.

Master data (from Excel)      -> retailer_master, product_master, purchase_history,
                                 distributor_inventory, retailer_preferences, call_scenarios
Operational data (created here) -> calls, cart_items, orders, order_lines, callbacks,
                                   escalations, market_insights, call_notes, call_queue

In production the master tables would be replaced by adapters to Marico's
DMS / SFA systems; everything above this module talks only to these tables.
"""
import sqlite3
import threading

import pandas as pd

from .config import DB_PATH, EXCEL_PATH

SHEETS = {
    "Retailer_Master": "retailer_master",
    "Product_Master": "product_master",
    "Purchase_History": "purchase_history",
    "Distributor_Inventory": "distributor_inventory",
    "Retailer_Preferences": "retailer_preferences",
    "Call_Scenarios": "call_scenarios",
}

OPS_SCHEMA = """
CREATE TABLE IF NOT EXISTS calls(
    call_id TEXT PRIMARY KEY, retailer_id TEXT, mode TEXT,
    started_at TEXT, ended_at TEXT, verified INTEGER DEFAULT 0,
    outcome TEXT, summary TEXT,
    cart_version INTEGER DEFAULT 0, summary_version INTEGER DEFAULT -1, xsell_offered INTEGER DEFAULT 0,
    transcript TEXT);
CREATE TABLE IF NOT EXISTS cart_items(
    call_id TEXT, sku_id TEXT, qty INTEGER, PRIMARY KEY(call_id, sku_id));
CREATE TABLE IF NOT EXISTS orders(
    order_id TEXT PRIMARY KEY, call_id TEXT, retailer_id TEXT, distributor_id TEXT,
    created_at TEXT, total_value_inr REAL, status TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS order_lines(
    order_id TEXT, sku_id TEXT, qty INTEGER, unit_price_inr REAL, line_value_inr REAL);
CREATE TABLE IF NOT EXISTS callbacks(
    id INTEGER PRIMARY KEY AUTOINCREMENT, call_id TEXT, retailer_id TEXT,
    requested_time TEXT, reason TEXT, status TEXT DEFAULT 'OPEN', created_at TEXT);
CREATE TABLE IF NOT EXISTS escalations(
    id INTEGER PRIMARY KEY AUTOINCREMENT, call_id TEXT, retailer_id TEXT,
    category TEXT, details TEXT, status TEXT DEFAULT 'OPEN', created_at TEXT);
CREATE TABLE IF NOT EXISTS market_insights(
    id INTEGER PRIMARY KEY AUTOINCREMENT, call_id TEXT, retailer_id TEXT,
    insight TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS call_notes(
    id INTEGER PRIMARY KEY AUTOINCREMENT, call_id TEXT, retailer_id TEXT,
    created_at TEXT, outcome TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS call_queue(
    id INTEGER PRIMARY KEY AUTOINCREMENT, retailer_id TEXT, priority REAL,
    slot TEXT, reason TEXT, status TEXT DEFAULT 'PENDING', attempts INTEGER DEFAULT 0,
    call_id TEXT, created_at TEXT, updated_at TEXT);
"""

# One process-wide lock serialises writes so parallel call workers stay consistent
# on SQLite. (Production: a real OLTP database with row-level locking.)
write_lock = threading.RLock()


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    return con


def init_db(reset: bool = False) -> None:
    """Load master data from Excel. reset=True also wipes operational data."""
    if reset and DB_PATH.exists():
        DB_PATH.unlink()
    con = connect()
    for sheet, table in SHEETS.items():
        df = pd.read_excel(EXCEL_PATH, sheet_name=sheet, dtype=str)
        df = df.dropna(how="all")
        for col in df.columns:
            df[col] = df[col].str.strip()
        df.to_sql(table, con, if_exists="replace", index=False)
    con.executescript(OPS_SCHEMA)
    con.commit()
    con.close()


def rows(sql: str, params=()) -> list[dict]:
    con = connect()
    try:
        return [dict(r) for r in con.execute(sql, params).fetchall()]
    finally:
        con.close()


def row(sql: str, params=()) -> dict | None:
    r = rows(sql, params)
    return r[0] if r else None


def execute(sql: str, params=()) -> int:
    with write_lock:
        con = connect()
        try:
            cur = con.execute(sql, params)
            con.commit()
            return cur.lastrowid
        finally:
            con.close()


if __name__ == "__main__":
    init_db(reset=True)
    for t in SHEETS.values():
        print(t, row(f"SELECT COUNT(*) n FROM {t}")["n"])
