"""Central configuration. Everything environment-specific lives here."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

EXCEL_PATH = ROOT / "data" / "Marico_Synthetic_Data.xlsx"
DB_PATH = Path(os.getenv("MARICO_DB", ROOT / "data" / "marico.db"))  # eval uses its own copy
ORDERS_DIR = Path(os.getenv("MARICO_ORDERS_DIR", ROOT / "outputs" / "orders"))

# LLM chain, "provider:model" tried in order. A model that is rate limited (429),
# overloaded (503) or slow (timeout) falls through to the next one immediately.
# Free tiers: Groq = fast but 8k tokens/min per model; Gemini = slower, larger quota.
MODEL_CHAIN = [m.strip() for m in os.getenv(
    "MODEL_CHAIN",
    # each Groq model has its OWN free per-minute token budget -> three Groq models ~ 3x capacity
    "groq:openai/gpt-oss-120b,groq:openai/gpt-oss-20b,groq:qwen/qwen3.8-27b,"
    "google:gemini-3.5-flash-lite,google:gemini-4-hydrogen",
).split(",") if m.strip()]
TEMPERATURE = float(os.getenv("TEMPERATURE", "0.3"))
LLM_TIMEOUT_S = float(os.getenv("LLM_TIMEOUT_S", "12"))
# Client-side request limiter per provider, shared by all calls/workers.
def _keys(multi: str, single: str) -> list[str]:
    """Several free-tier keys may be given comma-separated (GROQ_API_KEYS=k1,k2): each key has
    its own daily/per-minute budget, and the agent rotates to the next key when one runs dry."""
    raw = os.getenv(multi) or os.getenv(single) or ""
    return [k.strip() for k in raw.split(",") if k.strip()]


API_KEYS = {"groq": _keys("GROQ_API_KEYS", "GROQ_API_KEY"),
            "google": _keys("GOOGLE_API_KEYS", "GOOGLE_API_KEY")}

PROVIDER_RPM = {"groq": float(os.getenv("GROQ_RPM", "30")),
                "google": float(os.getenv("GOOGLE_RPM", "14"))}

# The synthetic snapshot is dated 2026-11-20 (inventory Last_Updated, and
# Order_Date + Days_Since_Last_Order). All "days since" logic uses this as-of date.
DATA_AS_OF = "2026-11-20"

AGENT_NAME = "Rohan"
COMPANY = "Marico"
