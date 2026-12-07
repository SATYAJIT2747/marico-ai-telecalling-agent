"""Recommendation engine: what to recommend, how much, and the one cross-sell.

Reorder logic (per SKU the retailer already buys)
    due_ratio      = days_since_last_order / retailer purchase cycle (days)
    cycle_need     = avg_monthly_qty * cycle_days / 30
    suggested_qty  = round((last_qty + cycle_need) / 2)  -> blends habit and trend
                     capped at distributor stock, floored at MOQ
    SKUs with due_ratio >= 0.7 are "due"; they lead the conversation.

Cross-sell logic (exactly one, never pushy)
    1. Retailer_Preferences.Cross_Sell_Opportunity mapped to concrete SKUs
    2. Fallback: peer basket — most common SKU among same-segment outlets that
       this retailer does not buy yet
    Only in-stock SKUs are ever suggested.
"""
from collections import Counter

from .. import db
from . import catalog, retailers

CROSS_SELL_MAP = {
    "parachute 200 ml to 500 ml trade-up": ["P001"],
    "saffola gold replenishment": ["P006", "P007"],
    "livon / set wet personal care cross-sell": ["P012", "P014", "P015", "P013"],
    "saffola oats cross-sell": ["P009", "P011", "P010"],
}
DUE_THRESHOLD = 0.7


def reorder_suggestions(retailer_id: str) -> list[dict]:
    prof = retailers.profile(retailer_id)
    if not prof:
        return []
    cycle = max(int(prof["freq_days"] or 30), 1)
    stock = {c["SKU_ID"]: c for c in catalog.catalogue_with_stock(prof["Distributor_ID"])}
    out = []
    for h in retailers.purchase_history(retailer_id):
        need = h["avg_monthly"] * cycle / 30
        suggested = round((h["last_qty"] + need) / 2)
        s = stock.get(h["SKU_ID"])
        avail = s["stock"] if s else 0
        moq = s["moq"] if s else 1
        out.append({
            "sku_id": h["SKU_ID"],
            "name": f'{h["Product_Name"]} {h["Pack_Size"]}',
            "last_qty": h["last_qty"],
            "prev_qty": h["prev_qty"],
            "avg_monthly": h["avg_monthly"],
            "days_since": h["days_since"],
            "due_ratio": round(h["days_since"] / cycle, 2),
            "due": h["days_since"] / cycle >= DUE_THRESHOLD,
            "suggested_qty": max(min(suggested, avail), moq) if avail > 0 else 0,
            "stock": avail,
            "price_inr": s["price"] if s else None,
        })
    out.sort(key=lambda r: (-r["due_ratio"], -(r["price_inr"] or 0) * r["suggested_qty"]))
    return out


def cross_sell(retailer_id: str) -> dict | None:
    prof = retailers.profile(retailer_id)
    if not prof:
        return None
    dist = prof["Distributor_ID"]
    bought = {h["SKU_ID"] for h in retailers.purchase_history(retailer_id)}
    opp = (prof["Cross_Sell_Opportunity"] or "").strip()
    for sku in CROSS_SELL_MAP.get(opp.lower(), []):
        if catalog.stock_of(dist, sku) > 0:
            p = catalog.get_product(sku)
            return {"sku_id": sku, "name": catalog.label(p),
                    "price_inr": float(p["Distributor_Billing_Price_INR"]),
                    "reason": opp, "source": "retailer_preferences"}
    # Fallback: what similar outlets buy that this one doesn't.
    peers = db.rows(
        """SELECT h.SKU_ID FROM purchase_history h
           JOIN retailer_master m USING (Retailer_ID)
           WHERE m.Retailer_Segment = ? AND m.Retailer_ID != ?""",
        (prof["Retailer_Segment"], retailer_id),
    )
    for sku, n in Counter(r["SKU_ID"] for r in peers).most_common():
        if sku not in bought and catalog.stock_of(dist, sku) > 0:
            p = catalog.get_product(sku)
            return {"sku_id": sku, "name": catalog.label(p),
                    "price_inr": float(p["Distributor_Billing_Price_INR"]),
                    "reason": f"Popular with similar {prof['Retailer_Segment']}-segment outlets "
                              f"({n} of them stock it); not yet in this store",
                    "source": "peer_basket"}
    return None
