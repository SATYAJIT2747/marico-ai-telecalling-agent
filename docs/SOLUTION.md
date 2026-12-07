# AI-Powered General Trade Telecalling: Solution Design

Covers deliverables B (architecture and scale roadmap), C (business logic), D (business impact) and E (future roadmap).
The working prototype (A) is described in the [README](../README.md).

---

## 1. Design principle: the LLM talks, code decides

A telecalling agent that places orders against real distributor stock cannot rely on a language model to "remember" rules.
The prototype therefore splits responsibilities:

| Layer | Owns | Examples |
|---|---|---|
| **LLM (conversation)** | Understanding the retailer, choosing words, language, tone | Hinglish to Devanagari, mirroring a switch to English, handling "thoda zyada" |
| **Tools + services (code)** | Every rule that money or trust depends on | stock cap, MOQ, read-back-before-place, identity gate, one cross-sell, DNC, order JSON |
| **Router (code)** | Which tools and context the LLM may see at each stage | `place_order` does not even exist until the order has been read back |

So a hallucination can produce a bad *sentence*, but not a bad *order*. These rules are enforced in code and verified by the scenario evaluation:

- An out-of-stock SKU cannot enter the cart.
- Quantity cannot exceed distributor stock.
- An order cannot be placed unless the latest version of the cart was read back (`cart_version == summary_version`).
- Nothing can be added before the retailer has spoken after identity confirmation.
- No account data is visible before identity is confirmed.
- A Do-Not-Call retailer cannot be dialled.

---

## 2. Prototype architecture (what is built)

```mermaid
flowchart LR
  subgraph Plan["Daily planning (batch, no LLM)"]
    P[Planner<br/>score = urgency + value + follow-up<br/>skip DNC / cooldown / not due] --> Q[(Call queue<br/>priority + time slot)]
  end
  Q --> W1[Worker 1] & W2[Worker 2] & W3[Worker N]
  subgraph Call["One call = one LangGraph thread"]
    direction LR
    V[Voice in<br/>STT] --> R{Stage router<br/>greeting / ordering /<br/>confirming / closing}
    R --> A[LLM agent<br/>Groq gpt-oss-120b<br/>-> failover chain]
    A <--> T[Guarded tools]
    A --> O[Voice out<br/>neural TTS + filler]
  end
  W1 & W2 & W3 --> Call
  T --> DB[(Retailer data, stock,<br/>cart, orders, memory)]
  T --> J[Order JSON<br/>to distributor]
  T --> X[Callbacks / escalations /<br/>DNC / market insights]
```

**Components**

| Component | Prototype | File |
|---|---|---|
| Planner | Deterministic priority scoring over all retailers | `app/planner.py` |
| Queue | SQLite `call_queue`, atomic claim, retry with max 3 attempts | `app/workers.py` |
| Workers | Thread pool; each call is its own LangGraph thread (`thread_id = call_id`) | `app/workers.py` |
| Agent | LangGraph `StateGraph`: agent ⇄ ToolNode loop | `app/agent/graph.py` |
| Stage router | Derived from DB state each turn; exposes 5–11 of 12 tools | `app/agent/router.py` |
| Prompt | Static persona first (cacheable prefix), volatile brief last | `app/agent/prompts.py` |
| LLM | Groq `gpt-oss-120b` → `gpt-oss-20b` → Gemini Flash-Lite; per-provider token bucket; on every failure "line unclear, please repeat" (never a dead call) | `app/agent/graph.py` |
| Memory | 4 layers, see below | `app/services/*` |
| Voice | Browser STT (Web Speech, hi-IN/ta-IN/...), edge-tts Indian neural voices chosen by script, "जी, एक second..." filler when the LLM is slow | `app/voice.py`, `static/app.js` |
| Evaluation | 19 brief scenarios, graded by DB state | `eval/run_eval.py` |

**Memory layers**

| Layer | What | Used for |
|---|---|---|
| Permanent | Retailer master and preferences: language, window, brands, DNC | Greeting language, when to call |
| Transactional | Purchase history (1,000 lines) | What and how much to recommend |
| Episodic | One note per finished call (`call_notes`) and open escalations | "Last time you said...", follow up on complaints |
| Working | Cart (DB, versioned) and conversation (LangGraph checkpointer) | The current call |

---

## 3. Scaling to 5 lakh outlets a day

### 3.1 Capacity maths

| Assumption | Value |
|---|---|
| Calls per day | 500,000 |
| Average connected call | 2.5 min (150 s), about 8 turns |
| Calling hours | 10:00–19:00 (9 h) |
| Preferred windows in the data | 10–12: 12%, 12–14: 29%, 15–17: 19%, **17–19: 40%** |

- Flat average concurrency = 500,000 × 150 s ÷ 32,400 s ≈ **2,300 concurrent calls**.
- With the real window mix, the 17–19 slot alone needs 200,000 × 150 ÷ 7,200 ≈ **4,200 concurrent calls**.
- Lever: the planner pulls low-risk retailers (High segment, flexible) into 15–17, or calls them pre-window. That flattens the peak towards about 3,000 lines, cutting telephony and GPU capacity by about 30%.
- LLM load: about 1.5 LLM calls per turn gives roughly 12 per call and **6 M LLM requests a day**, peaking at about 550 req/s.

### 3.2 Production architecture

```mermaid
flowchart TB
  N[Nightly batch<br/>Spark/BigQuery: scoring for 5 lakh outlets] --> K[(Kafka / SQS<br/>partitioned by region + slot)]
  K --> S[Dialer / scheduler<br/>respects window, DNC, retry backoff,<br/>TRAI calling hours]
  S --> TEL[Telephony<br/>SIP trunk / Exotel / Twilio<br/>media over WebSocket]
  TEL <--> VW[Voice workers, stateless pods<br/>streaming STT -> agent -> streaming TTS<br/>autoscaled on concurrent calls]
  VW --> LLM[LLM gateway<br/>routing + fallbacks + rate limits<br/>prefix cache, small model by default]
  VW --> RS[(Redis<br/>call state, cart, rate limits)]
  VW --> PG[(Postgres<br/>orders, retailers, memory)]
  VW --> INV[Distributor inventory API<br/>reserve stock on confirm]
  PG --> DMS[Distributor DMS / ERP<br/>order JSON]
  VW --> OBS[Observability<br/>transcripts, QA sampling, metrics]
  VW --> HUM[Human agent desk<br/>warm transfer + callbacks]
```

What changes from the prototype, and why:

| Prototype | Production | Why |
|---|---|---|
| SQLite + write lock | Postgres (orders), Redis (live state) | Row-level locking, about 2,000+ writes/s at peak |
| SQLite queue, thread workers | Kafka/SQS + stateless K8s pods | Horizontal scale, crash-safe retries |
| In-memory token bucket | Redis-backed distributed limiter in an LLM gateway | One budget across thousands of pods |
| In-process checkpointer | Redis/Postgres LangGraph checkpointer | Call survives a pod restart |
| Stock read from Excel | Distributor inventory API with **reservation** on confirm | No double-selling across parallel calls |
| Browser STT/TTS | Streaming Indic ASR + streaming TTS on telephony audio | Sub-second turn latency |
| Free Groq/Gemini | Small fine-tuned model (self-hosted or provider) with prefix caching; large model only as fallback | Cost and latency at 6 M requests/day |

### 3.3 Latency budget per turn (target under 1.5 s to first audio)

| Step | Target |
|---|---|
| End-of-speech detection | 300 ms |
| Streaming STT final | 200 ms |
| LLM time to first token | 400 ms (cached prefix) |
| TTS first audio chunk | 200 ms |
| Tool calls (DB) | under 50 ms |

- Masking: a filler phrase plays when the LLM is slow; this is in the prototype.
- Stage routing keeps the prompt small (the greeting stage has no account data and 5 tools).

### 3.4 Indicative cost per call (assumptions, to be validated in pilot)

| Item | Assumption | ₹ / call |
|---|---|---|
| Telephony | 2.5 min × ₹0.50/min bulk SIP | 1.25 |
| STT + TTS | about 2.5 min audio | 0.40 |
| LLM | about 30k input tokens (70% cached) + 1k output on a small model | 0.15–0.30 |
| Infra + overhead | | 0.20 |
| **Total AI call** | | **about ₹2–2.2** |
| Human telecaller | about ₹22k/month ÷ about 1,800 connected calls/month + overhead | about ₹15 |

---

## 4. Business logic (deliverable C)

### When to call (planner, `app/planner.py`)

```
priority = 0.5 × urgency + 0.3 × outlet value + 0.2 × follow-up
  urgency   = most-overdue SKU's (days since last order ÷ retailer's cycle), capped at 2× cycle
  value     = typical order value ÷ largest outlet
  follow-up = 1.0 if a callback was requested, 0.5 if a complaint is open
hard rules: never DNC · skip if nothing is ≥ 0.7 of its cycle (saves the call) ·
            2-day cooldown unless they asked for a callback · slot = preferred window
            (or the callback time) · no answer → retry, at most 3 attempts
```

### What and how much to recommend (`app/services/recommend.py`)

- **What:** SKUs the retailer already buys, most overdue first (due_ratio ≥ 0.7). Out-of-stock SKUs are never suggested.
- **How much:** `suggested = round((last_qty + avg_monthly × cycle/30) ÷ 2)`, capped by distributor stock.
  - This blends habit (the last order) with trend (the monthly run-rate), so it doesn't over-push.
- The agent says **"last time you took 12"** and asks. It never adds a quantity the retailer did not say.

### When to cross-sell

- **Exactly once per call**, only **after** the retailer has said they are done, and before the read-back. This is enforced in `get_order_summary`.
- **What:**
  1. The retailer's `Cross_Sell_Opportunity` from the data, mapped to a concrete in-stock SKU. Examples: Parachute 200 ml trade-up to 500 ml; Saffola Gold replenishment.
  2. Fallback: the SKU most stocked by peer outlets in the same segment that this store doesn't carry ("13 similar outlets stock it").
- It is skipped if the item is already in the cart or out of stock. A "no" is accepted on the first refusal.

### When to escalate (to a human or a callback)

| Trigger | Action |
|---|---|
| Asks for a person | `escalate_to_human(HUMAN_REQUEST)`, never obstruct |
| Complaint about a past order | Capture details, `COMPLAINT` ticket, then ask gently about today |
| Discount, scheme, credit, delivery date asked | No promise; `DISCOUNT_REQUEST` / `PRODUCT_QUERY` to the sales rep |
| Busy | Callback at their time, no pushing |
| "Don't call again" | DNC flag; all queued calls cancelled |
| Wrong person | Apologise, disclose nothing, close |
| 3 failed LLM attempts / repeated unclear speech | "Line unclear" retry → callback (roadmap: warm transfer) |

### Order integrity

- Every change bumps `cart_version`. A read-back stores `summary_version`, and `place_order` requires the two to be equal.
- Stock is decremented atomically on confirmation. An order is a JSON record with these fields:
  - retailer ID, distributor ID
  - SKU, quantity, price and value per line
  - status `CONFIRMED_BY_RETAILER`
  - channel `AI_TELECALL`

---

## 5. Business impact (deliverable D)

From the synthetic data:
- 100 outlets
- average order ₹6,336 (median ₹5,946)
- average reorder cycle 17.8 days, so about ₹17.3k per outlet per month
- 16 of 200 distributor–SKU pairs are out of stock

| Lever | Mechanism | Indicative effect (to pilot) |
|---|---|---|
| **Coverage** | Calls every due outlet on its cycle, including long-tail Low/Rural outlets that reps skip | Long-tail outlets reached every cycle instead of every 2–3 cycles |
| **Lines per order** | Agent walks through *all* due SKUs, not just the top 2 | +1 line per order |
| **Cross-sell** | 1 relevant offer per call; say 10–15% acceptance | +3–5% value per order |
| **Lost sales avoided** | Stock-aware: offers in-stock alternatives instead of failing an order | Out-of-stock demand logged as a signal for distributor replenishment |
| **Cost to serve** | about ₹2 vs about ₹15 per call | Human reps reassigned to high-value and escalated accounts |
| **Data** | Every call yields structured outcome, objection, competitor insight | Market intelligence (e.g. competitor schemes) in a weekly feed |

North-star metrics for the pilot:
- orders per 100 dialled
- average order value vs the rep baseline
- cross-sell acceptance
- escalation rate
- order accuracy (0 wrong-SKU/qty disputes)
- complaint rate
- cost per order

---

## 6. Future roadmap (deliverable E)

| Phase | Scope |
|---|---|
| **0: Now (prototype)** | Text + voice agent, guardrails, planner/queue/workers, 19-scenario eval |
| **1: Pilot (1 distributor, 500 outlets, 6 weeks)** | Exotel/SIP telephony, streaming Indic STT/TTS (AI4Bharat / Sarvam for Odia and Assamese), live DMS order push, A/B vs human reps, human QA on 5% of calls |
| **2: Scale (1 state → national)** | Kafka + K8s voice workers, Redis/Postgres, LLM gateway, small fine-tuned model on pilot transcripts, inventory reservation API, warm transfer to human desk |
| **3: Intelligence** | Learn best call time and recommendation quantities per outlet (bandits), scheme-aware offers from an approved scheme table, demand forecasting from call signals, WhatsApp order confirmation and payment links |
| **Governance** | TRAI DND and calling-hour compliance, consent and recording notice, PII minimisation in logs, red-team scenario suite run on every prompt or model change (this repo's eval is the seed) |
