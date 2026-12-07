# Marico AI Telecalling Agent — Build Challenge

AI sales agent that calls General Trade retailers, talks in their language, recommends
products from their purchase history, checks distributor stock, and captures a confirmed,
structured order.

**Stack:** Python · LangGraph · Gemini 2.5 Flash · SQLite · Flask · HTML/CSS/JS · edge-tts (voice)

---

## 📋 Progress log (newest at bottom)

| # | Date | Step | Status | Notes |
|---|------|------|--------|-------|
| 1 | 07 Dec | Read case brief + dataset, profiled the data | ✅ Done | Found data traps (see below) |
| 2 | 07 Dec | Project setup: `.venv` via uv, folders | ✅ Done | langgraph, langchain-google-genai, flask, edge-tts, openpyxl, pandas |
| 3 | 07 Dec | **Data layer** `app/db.py` — Excel → SQLite + operational tables | ✅ Done | 100 retailers, 20 SKUs, 1000 history rows, 200 inventory rows, 19 scenarios |
| 4 | 07 Dec | **Services** — catalogue/stock, retailer memory, recommendation engine | ✅ Done | `app/services/catalog.py`, `retailers.py`, `recommend.py` |
| 5 | 07 Dec | Services — order cart + call outcomes (callbacks, escalations, DNC…) | 🔄 In progress | `orders.py`, `outcomes.py` |
| 6 | | LangGraph agent (text chat) + tools + guardrails | ⏳ Next | |
| 7 | | CLI chat to test the agent | ⏳ | |
| 8 | | Planner + call queue + parallel workers | ⏳ | |
| 9 | | Flask server + HTML chat UI | ⏳ | |
| 10 | | Voice: browser mic (STT) + edge-tts (TTS) | ⏳ | |
| 11 | | AI retailer simulator + 19-scenario test runner | ⏳ | |
| 12 | | Docs: architecture, business logic, impact, roadmap + slides | ⏳ | |

---

## 🧠 Key design decisions

1. **The LLM talks, code decides.** Gemini handles conversation; every fact/action (stock,
   price, order, policy) goes through validated tools. The LLM cannot invent a price,
   exceed stock, or place an order without a read-back + explicit "yes".
2. **The order cart lives in the database, not in the LLM's memory.** Quantity changes and
   read-back corrections update structured state → the final order is always exact.
3. **4 memory layers:** permanent (profile/preferences), transactional (purchase history),
   episodic (notes from past calls), working (current call state in LangGraph).
4. **Identity gate:** no purchase history is revealed until the person is confirmed as the
   retailer (scenario CS15).
5. **Planner → queue → parallel workers** — same shape as production, just fewer workers.

## ⚠️ Data observations (imperfect-data handling)

- **R001 Sharma Traders (the brief's own example) is `Do_Not_Call = Yes`** → planner skips it.
- The example script's SKUs (Parachute 500 ml, Saffola Gold 1 L) are not in R001's history.
- README says 100 inventory rows / 20 scenarios; actual file has **200** rows / **19** scenarios.
- **10 languages** — Hindi is only 30% of retailers.
- 16 distributor–SKU combinations are out of stock.
- Data snapshot date is **2026-11-20** (inventory `Last_Updated`; order date + days-since) —
  used as the "as-of" date.

## 📁 Folder structure

```
data/          Excel + marico.db (generated)
app/
  config.py    settings (model, paths)
  db.py        Excel → SQLite loader + operational tables
  services/    business logic: catalog, retailers (memory), recommend, orders, outcomes
  agent/       LangGraph graph, prompts, tools
outputs/orders structured order JSON files
static/        web UI (HTML/CSS/JS)
tests/         scenario test runner
docs/          architecture & business documents
```

## ▶️ How to run (so far)

```bash
uv venv .venv && uv pip install --python .venv/Scripts/python.exe langgraph langchain-google-genai flask edge-tts openpyxl python-dotenv pandas
.venv/Scripts/python.exe -m app.db        # build data/marico.db from the Excel
```

Create `.env` in the project root:
```
GOOGLE_API_KEY=your_key_here
```
