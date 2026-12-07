"""Central configuration. Everything environment-specific lives here."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

EXCEL_PATH = ROOT / "data" / "Marico_Synthetic_Data.xlsx"
DB_PATH = ROOT / "data" / "marico.db"
ORDERS_DIR = ROOT / "outputs" / "orders"

# LLM (free-tier Gemini). Primary model + fallbacks tried in order when the
# primary is overloaded (503) / times out (504) / is rate limited (429).
MODEL_NAME = os.getenv("MODEL_NAME", "gemini-3.5-flash-lite")
FALLBACK_MODELS = [m.strip() for m in os.getenv(
    "FALLBACK_MODELS", "gemini-4-hydrogen,gemini-2.5-flash-lite").split(",") if m.strip()]
TEMPERATURE = float(os.getenv("TEMPERATURE", "0.3"))
LLM_TIMEOUT_S = float(os.getenv("LLM_TIMEOUT_S", "12"))
# Client-side rate limiter shared by all calls/workers, to stay inside free-tier quota.
LLM_RPM = float(os.getenv("LLM_RPM", "14"))

# The synthetic snapshot is dated 2026-11-20 (inventory Last_Updated, and
# Order_Date + Days_Since_Last_Order). All "days since" logic uses this as-of date.
DATA_AS_OF = "2026-11-20"

AGENT_NAME = "Rohan"
COMPANY = "Marico"
