"""Central configuration. Everything environment-specific lives here."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

EXCEL_PATH = ROOT / "data" / "Marico_Synthetic_Data.xlsx"
DB_PATH = ROOT / "data" / "marico.db"
ORDERS_DIR = ROOT / "outputs" / "orders"

# LLM
MODEL_NAME = os.getenv("MODEL_NAME", "gemini-2.5-flash")
TEMPERATURE = float(os.getenv("TEMPERATURE", "0.3"))

# The synthetic snapshot is dated 2026-11-20 (inventory Last_Updated, and
# Order_Date + Days_Since_Last_Order). All "days since" logic uses this as-of date.
DATA_AS_OF = "2026-11-20"

AGENT_NAME = "Rohan"
COMPANY = "Marico"
