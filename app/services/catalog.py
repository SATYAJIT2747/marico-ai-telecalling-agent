"""Product catalogue + distributor inventory lookups."""
from .. import db


def get_product(sku_id: str) -> dict | None:
    return db.row("SELECT * FROM product_master WHERE SKU_ID = ?", (sku_id.upper().strip(),))


def catalogue_with_stock(distributor_id: str) -> list[dict]:
    """All SKUs with this distributor's live stock. Used to ground the agent."""
    return db.rows(
        """SELECT p.SKU_ID, p.Brand, p.Product_Name, p.Pack_Size, p.Category,
                  CAST(p.MRP_INR AS REAL) AS mrp,
                  CAST(p.Distributor_Billing_Price_INR AS REAL) AS price,
                  p.Selling_Unit, CAST(p.MOQ_Units AS INTEGER) AS moq,
                  COALESCE(CAST(i.Available_Stock_Units AS INTEGER), 0) AS stock
           FROM product_master p
           LEFT JOIN distributor_inventory i
             ON i.SKU_ID = p.SKU_ID AND i.Distributor_ID = ?
           ORDER BY p.SKU_ID""",
        (distributor_id,),
    )


def stock_of(distributor_id: str, sku_id: str) -> int:
    r = db.row(
        """SELECT CAST(Available_Stock_Units AS INTEGER) AS s FROM distributor_inventory
           WHERE Distributor_ID = ? AND SKU_ID = ?""",
        (distributor_id, sku_id),
    )
    return int(r["s"]) if r and r["s"] is not None else 0


def alternatives(distributor_id: str, sku_id: str, limit: int = 2) -> list[dict]:
    """In-stock substitutes: same brand+category first, then same category."""
    p = get_product(sku_id)
    if not p:
        return []
    cands = [
        c for c in catalogue_with_stock(distributor_id)
        if c["SKU_ID"] != sku_id and c["Category"] == p["Category"] and c["stock"] > 0
    ]
    cands.sort(key=lambda c: (c["Brand"] != p["Brand"], c["Product_Name"] != p["Product_Name"]))
    return [
        {"sku_id": c["SKU_ID"], "name": f'{c["Product_Name"]} {c["Pack_Size"]}',
         "price_inr": c["price"], "stock": c["stock"]}
        for c in cands[:limit]
    ]


def label(p: dict) -> str:
    return f'{p["Product_Name"]} {p["Pack_Size"]}'
