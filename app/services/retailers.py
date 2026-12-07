"""Retailer memory: permanent profile, transactional history, episodic call notes."""
from .. import db


def profile(retailer_id: str) -> dict | None:
    """Permanent memory: master data + preferences."""
    return db.row(
        """SELECT m.*, p.Preferred_Calling_Window, p.Preferred_Brands,
                  CAST(p.Purchase_Frequency_Days AS INTEGER) AS freq_days,
                  CAST(p.Typical_Order_Value_INR AS REAL) AS typical_order_value,
                  p.Cross_Sell_Opportunity, p.Do_Not_Call_Flag
           FROM retailer_master m JOIN retailer_preferences p USING (Retailer_ID)
           WHERE m.Retailer_ID = ?""",
        (retailer_id.upper().strip(),),
    )


def purchase_history(retailer_id: str) -> list[dict]:
    """Transactional memory."""
    return db.rows(
        """SELECT h.SKU_ID, p.Product_Name, p.Pack_Size, p.Brand, h.Order_Date,
                  CAST(h.Last_Order_Quantity_Units AS INTEGER) AS last_qty,
                  CAST(h.Previous_Order_Quantity_Units AS INTEGER) AS prev_qty,
                  CAST(h.Average_Monthly_Quantity_Units AS INTEGER) AS avg_monthly,
                  CAST(h.Days_Since_Last_Order AS INTEGER) AS days_since
           FROM purchase_history h JOIN product_master p USING (SKU_ID)
           WHERE h.Retailer_ID = ? ORDER BY h.SKU_ID""",
        (retailer_id,),
    )


def past_calls(retailer_id: str, limit: int = 5) -> list[dict]:
    """Episodic memory: what happened on previous calls."""
    return db.rows(
        """SELECT created_at, outcome, note FROM call_notes
           WHERE retailer_id = ? ORDER BY id DESC LIMIT ?""",
        (retailer_id, limit),
    )


def open_issues(retailer_id: str) -> list[dict]:
    return db.rows(
        """SELECT category, details, created_at FROM escalations
           WHERE retailer_id = ? AND status = 'OPEN' ORDER BY id DESC""",
        (retailer_id,),
    )


def is_dnc(retailer_id: str) -> bool:
    p = profile(retailer_id)
    return bool(p) and (p["Do_Not_Call_Flag"] or "").lower() == "yes"
