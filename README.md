# Marico AI Telecalling Agent — Build Challenge

AI sales agent that calls General Trade retailers, talks in their language, recommends
products from their purchase history, checks distributor stock, and captures a confirmed,
structured order.

**Stack:** Python · LangGraph · Groq (gpt-oss-120b) + Gemini failover · SQLite · Flask · HTML/CSS/JS · edge-tts (voice)

---

## 📋 Progress log (newest at bottom)

| # | Date | Step | Status | Notes |
|---|------|------|--------|-------|
| 1 | 07 Dec | Read case brief + dataset, profiled the data | ✅ Done | Found data traps (see below) |
| 2 | 07 Dec | Project setup: `.venv` via uv, folders | ✅ Done | langgraph, langchain-google-genai, flask, edge-tts, openpyxl, pandas |
| 3 | 07 Dec | **Data layer** `app/db.py` — Excel → SQLite + operational tables | ✅ Done | 100 retailers, 20 SKUs, 1000 history rows, 200 inventory rows, 19 scenarios |
| 4 | 07 Dec | **Services** — catalogue/stock, retailer memory, recommendation engine | ✅ Done | `app/services/catalog.py`, `retailers.py`, `recommend.py` |
| 5 | 07 Dec | Services — order cart + call outcomes (callbacks, escalations, DNC…) | ✅ Done | `orders.py`, `outcomes.py`; guardrails tested (stock cap, read-back before place, atomic stock decrement) |
| 6 | 07 Dec | LangGraph agent (text chat) + 12 tools + guardrails | ✅ Done | `app/agent/` — identity gate, dynamic prompt with call brief, cross-sell enforced in code |
| 7 | 07 Dec | CLI chat + session API | ✅ Done | `python -m app.cli R003` — full Hindi order call passes (change 10→15, cross-sell, read-back, explicit yes, order JSON) |
| 7a | 07 Dec | Model setup for free tier | ✅ Done | `gemini-2.5-flash` retired for new keys → primary `gemini-3.5-flash-lite`, fallback `gemini-4-hydrogen` → `gemini-2.5-flash-lite`; shared rate limiter (14 RPM); if all models fail the agent says "line not clear, please repeat" instead of crashing |
| 7b | 07 Dec | Free-tier latency 4–25 s/turn on Gemini | ✅ Mitigated | Google paid tier not possible (needs ₹15k UPI mandate). Added **Groq** (gpt-oss-120b, ~1–2 s) as primary with multi-provider failover |
| 7c | 07 Dec | Prompt v2: −25% tokens, Devanagari-only Hindi, no invented facts (delivery dates), acknowledge-then-ask style; placed order auto-closes call in code | ✅ Done | Full order test: 4–7 s/turn, correct order, cross-sell once, call closed |
| 7d | 07 Dec | **Stage router** (code, no extra LLM call): greeting → ordering → confirming; each stage gets only its tools + context | ✅ Done | `app/agent/router.py` — smaller prompt, fewer wrong tool calls; place_order not even visible before read-back |
| 9 | 07 Dec | **Web app**: Flask API + HTML/CSS/JS UI | ✅ Done | `python -m app.server` → http://127.0.0.1:5000 — retailer list (DNC flagged), chat, quick test lines, live cart, tool-call log, order JSON, outcomes |
| 9a | 07 Dec | Bug fixes from manual testing | ✅ Done | Question asked together with "yes" was ignored (order auto-closed the call) → new **closing** stage: order frozen, agent answers last questions, then ends; a yes + question is answered before placing. Markdown read-backs stripped for voice. One language per turn. `end_call` idempotent |
| 9b | 07 Dec | **Code guards** found by the eval | ✅ Done | Agent closed a call as WRONG_PERSON on the first "Hello?" and once added an item the retailer never asked for → opening turn has no tools; `confirm_identity`/`set_order_item` refuse until the retailer has actually spoken |
| 8 | 07 Dec | **Planner + call queue + parallel workers** | ✅ Done | `python -m app.planner`, `python -m app.workers --workers 3 --max-calls 6`; priority = urgency + value + follow-up, DNC/cooldown/not-due skipped, atomic claim, retry ≤ 3; simulated retailer personas; **Campaign** tab in the web app |
| 10 | 07 Dec | **Voice** | ✅ Done | Browser mic STT (Chrome/Edge, retailer's language), edge-tts Indian neural voices picked by script (hi/ta/te/gu/kn/ml/bn/mr/en), "जी, एक second..." filler when the LLM is slow, hands-free turn-taking. No free Odia voice (roadmap) |
| 11 | 07 Dec | **19-scenario evaluation runner** | ✅ Done | `python -m eval.run_eval` → `outputs/eval/report.md`; fresh DB per scenario, graded by DB state |
| 12 | 07 Dec | Solution doc: architecture, 5-lakh scale maths, business logic, impact, roadmap | ✅ Done | [docs/SOLUTION.md](docs/SOLUTION.md) |
| 11a | 07 Dec | Eval run 1: **14/19 pass** | ✅ Fixed causes | Failures: guessed "2 box = 12 pcs", ignored a complaint, said "noted" without calling the tool, leaked raw `<|endcall|>` tokens, plus 2 ambiguous test lines → added a **deterministic intent detector** (`app/agent/intents.py`: complaint / box unit / discount / human / DNC / busy / English → per-turn prompt hint, 0 ms, no LLM), a box-unit guard in `set_order_item`, and token sanitising |
| 11b | 07 Dec | Live voice testing fixes | ✅ Done | Whisper STT (server) replaces browser STT; browser TTS (instant) + edge-tts fallback; 3 s end-of-speech pause with hysteresis; one male voice per call; End call / clean retailer switch; quantity-range guard ("1520" = "15-20"); **verifier** rejects replies that claim "noted"/totals without the tool; wait-and-retry on short rate limits instead of falling to a weaker model; last-6-turns history window; max_tokens + low reasoning |
| 11c | 07 Dec | ⚠️ Free-tier lesson | ✅ Mitigated | Groq free tier = **200k tokens/day per model**; three full eval runs used it up, and the agent fell back to a model that doesn't call tools. → **multi-key rotation** (`GROQ_API_KEYS=k1,k2,...` in `.env`), no-tool models only used for greetings. Rule: run the full eval on a separate key, never right before a demo |
| 11d | 08 Dec | Eval run 4: **11/19** → root-caused every failure | ✅ Fixed | The agent **picked quantities itself** (stock for "thoda zyada"), saved "Parachute chhoti bottle" without asking the pack, wrote tool calls **as text** (`endcall({...})`, `<tool_call>…`), ended on a "no" to the read-back, read back **and placed in the same turn**, and treated competitor news as a discount request → new code guards: **quantity must come from the retailer** (said by them, or proposed by the agent and accepted), **pack-ambiguity** guard, **place_order needs a yes after the read-back**, text tool calls converted into real ones (never spoken), close-nets for callback / DNC / no-order / wrong-person goodbyes, intents for competitor / unclear / not-interested / wrong-number, number words in 8 Indian languages |
| 11e | 08 Dec | **Surprise-scenario suite** `python -m eval.surprise` | ✅ 13/13 | 13 situations not in the brief: remove an item, product not in catalogue, delivery date, price question, "same as last time", angry retailer, "are you a robot?" (honest AI disclosure), last-second change at confirmation, udhaar/credit, Tamil retailer, "do darjan", three items in one breath, "you suggest" |
| 11f | 08 Dec | Final full run: **17/19** main + **13/13** surprise | ✅ 2 remaining fixed | CS13 (verifier forced a tool call the quantity guard had correctly refused → loop) and CS15 ("galat number" read as a complaint) fixed and re-verified individually (4/4 incl. regressions). Full re-run deferred: free-tier daily token budget used up |
| 13 | 09 Dec | **Submission slides**: Solution Presentation (5 slides) + Scalability Approach (3 slides) | ✅ Done | [docs/slides/solution.pdf](docs/slides/solution.pdf), [docs/slides/scalability.pdf](docs/slides/scalability.pdf) — HTML sources alongside, printed to PDF with Edge |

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
  agent/       LangGraph graph, stage router, prompts, tools
  session.py   call API (start_call / send) used by CLI, web, workers, eval
  planner.py   who to call today, when, why (priority queue)
  workers.py   parallel call workers + simulated retailers
  voice.py     TTS (edge-tts, voice chosen by script)
  server.py    Flask web server + JSON API
outputs/orders structured order JSON files
outputs/eval   evaluation report (report.md / report.json)
static/        web UI (HTML/CSS/JS): Live call + Campaign tabs
eval/          19-scenario evaluation (run_eval.py) + 13 surprise scenarios (surprise.py)
docs/          SOLUTION.md: architecture, scale, business logic, impact, roadmap
```

## 🤖 Model & rate limits

Multi-provider failover chain (`MODEL_CHAIN` in `.env` / `app/config.py`), tried in order:

| # | Model | Speed | Free-tier limit | Notes |
|---|---|---|---|---|
| 1 | groq: openai/gpt-oss-120b | ~1–2 s | 8k tokens/min, 1000 req/day | Best Hindi + tool use |
| 2 | groq: openai/gpt-oss-20b | ~1 s | 8k tokens/min, 1000 req/day | Separate budget |
| 3 | google: gemini-3.5-flash-lite | 1–15 s | larger | Overflow |
| 4 | google: gemini-4-hydrogen | — | often 503 | Overflow |

One LLM call ≈ 2,000 tokens, so Groq alone handles ~2 turns/min per model; overflow goes to Gemini.
Gemini 4 Neon/Carbon need a paid key (not used). Rate limiter per provider: `GROQ_RPM`, `GOOGLE_RPM`.

## ▶️ How to run

```bash
uv venv .venv && uv pip install --python .venv/Scripts/python.exe langgraph langchain-google-genai langchain-groq flask edge-tts openpyxl python-dotenv pandas
.venv/Scripts/python.exe -m app.db        # build data/marico.db from the Excel
.venv/Scripts/python.exe -m app.cli R003  # chat with the agent as retailer R003 (add --debug to see tool calls)
.venv/Scripts/python.exe -m app.server    # web app at http://127.0.0.1:5000 (tick "Voice" for mic + speech)
.venv/Scripts/python.exe -m app.planner   # print today's prioritised call plan
.venv/Scripts/python.exe -m app.workers --workers 3 --max-calls 6   # run calls in parallel
.venv/Scripts/python.exe -m eval.run_eval # 19 scenarios -> outputs/eval/report.md
.venv/Scripts/python.exe -m eval.surprise # 13 surprise scenarios -> outputs/eval/surprise_report.md
```

Create `.env` in the project root:
```
GOOGLE_API_KEY=your_key_here
GROQ_API_KEY=your_key_here
# optional: several free keys, rotated automatically when one runs out
# GROQ_API_KEYS=key1,key2,key3
```
