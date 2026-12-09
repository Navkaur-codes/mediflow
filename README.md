# MediFlow: AI Medicine Supply Intelligence

> Predict essential-medicine stockouts **before they happen**, cut expiry wastage, move surplus stock to where it is needed and plan purchases, all with an explanation of every decision.

![tests](https://img.shields.io/badge/tests-96%20passing-brightgreen) ![coverage](https://img.shields.io/badge/coverage-99%25-brightgreen) ![python](https://img.shields.io/badge/python-3.11-blue) ![license](https://img.shields.io/badge/license-MIT-lightgrey)

---

## 1. Chosen vertical

**Healthcare supply chain: "The Last-Mile Healthcare Crisis: Preventing Essential Medicine Stockouts Before They Happen".**

**Persona:** a district health supply officer or pharmacist-in-charge who oversees several facilities (a district hospital, community health centres and primary health centres). They need to know, each morning:

1. Which medicines will run out, where and when?
2. Which stock will expire unused?
3. Can a nearby facility's surplus cover the gap, and is it safe to move?
4. What must be ordered today, and how much?
5. *Why* does the system think so?

## 2. How the solution maps to the challenge

| Challenge feature | What MediFlow does | Where |
|---|---|---|
| **Predictive stockout intelligence** | Forecasts daily demand per facility × medicine (Holt's damped-trend exponential smoothing + weekday seasonality), then runs an expiry-aware FEFO stock simulation to find the exact stockout day. Risk is scored against the supplier lead time. | `services/forecasting.py`, `services/simulation.py`, `services/risk.py` |
| **Medicine expiry intelligence** | The same simulation shows which batches expire before they can be dispensed and how many units and how much money will be wasted. Each batch gets an action: *Redistribute*, *Use first (FEFO)* or *Monitor*. | `services/expiry.py` |
| **Smart resource redistribution** | Matches surplus to shortage, most urgent first. It protects the donor's own safety stock, sends earliest-expiring batches first (only as much as the receiver can use before expiry) and respects distance and cold-chain constraints. | `services/redistribution.py` |
| **Intelligent procurement planning** | Reorder-point policy with safety stock from forecast error. Quantities are net of proposed transfers. Each line has urgency, an order-by date and a cost estimate. CSV export. | `services/procurement.py` |
| **AI decision intelligence** | Every risk becomes an insight with *why* (cover vs lead time, rising trend, expiring stock, clinical criticality), *who is affected*, *recommended actions* and *expected impact*. An AI assistant answers questions grounded only in these facts. | `services/insights.py`, `services/assistant.py` |
| **Human in the loop** | Transfers are *proposals*. Authorised personnel approve or reject them in the UI or API. | `POST /api/transfers/{id}/decision` |

### The challenge's worked example, reproduced

The seed data contains the challenge's exact table (Medicine X = Amoxicillin, Y = ORS, Z = Paracetamol):

| Medicine | Facility A | Facility B | Facility C |
|---|---|---|---|
| X | 5 | 100 | 20 |
| Y | 80 | 10 | 15 |
| Z | 20 | 15 | 120 |

MediFlow then finds:
- **Facility A will run out of Medicine X in about 3 to 4 days** (CRITICAL: a new order takes 10 days).
- **Facility B has enough Medicine X**, but a 60-unit batch expires in 25 days and part of it will go unused.
- It proposes **transfer `TR-AMX-BA`**: B's *expiring* units go to A (32 km, 1-day transit, arrives before the stockout). This prevents A's stockout and B's wastage in one move.
- It also finds the mirror cases: **ORS** from A → B (B's demand is rising, as in a diarrhoea season), and **Paracetamol** from C (expiring surplus) → B and A.

A test asserts this scenario: `tests/test_redistribution_procurement.py::test_challenge_scenario_moves_expiring_medicine_x_from_b_to_a`.

## 3. Approach and logic

```mermaid
flowchart LR
    H[Consumption history<br/>90 days] --> F[Demand forecast<br/>Holt + weekday seasonality]
    F --> S[FEFO stock simulation<br/>batch-level, expiry-aware]
    B[Batches + expiry] --> S
    S --> R[Stockout risk<br/>cover vs lead time]
    S --> E[Expiry wastage]
    R --> T[Redistribution matcher]
    E --> T
    T --> P[Procurement plan<br/>net of transfers]
    R & E & T & P --> I[Explained insights]
    I --> UI[Dashboard + AI assistant]
```

### 3.1 Demand forecasting
- Weekday seasonal indices `s_d = mean(demand on weekday d) / overall mean`.
- Holt's linear smoothing on the de-seasonalised series (`α = 0.15`, `β = 0.1`) with a **damped trend** (`φ = 0.9`), so a short spike cannot blow up a 60-day forecast.
- Forecast `ŷ(t+k) = (level + Σ_{i≤k} φ^i·trend) × s_weekday`, floored at 0.
- The standard deviation of the residuals feeds the safety stock; a 4-week-vs-previous-4-week trend is reported for the explanations.

### 3.2 FEFO stock simulation (one pass, two answers)
Each day, batches that have expired are removed and recorded as **wastage**. The day's forecast demand is then dispensed from the earliest-expiring batches. The first day with unmet demand is the **stockout day**. Because expiry is taken into account, a shelf full of soon-to-expire stock is *not* counted as safe cover.

### 3.3 Risk scoring
| Level | Rule |
|---|---|
| CRITICAL | stockout ≤ supplier lead time (a new order cannot arrive in time) |
| HIGH | stockout ≤ lead time + safety buffer (7 days) |
| MEDIUM | stockout ≤ 30 days |
| LOW | no stockout within 30 days |

The score (0–100) combines time pressure (up to 80), clinical criticality (+10) and demand volatility (+10).

### 3.4 Redistribution
- **Receiver need** = `ceil(d × (L + safety)) − usable stock`, where `d` is forecast demand and `L` is lead time. This bridges the gap until an order arrives.
- **Donor capacity** = `usable − ceil(d × (L + 2·safety))` **plus** units that would expire anyway. Donors at HIGH or CRITICAL risk never donate.
- Donors that hold *expiring* stock are preferred, then the nearest donor.
- Batches move earliest-expiry first, capped at `receiver demand × (days to expiry − transit days)` so that nothing is sent only to expire at the receiver.
- Constraints: road distance ≤ 120 km (haversine × 1.3 road factor, 250 km/day transit), cold chain at both ends for insulin and oxytocin, minimum 5 units per transfer.

### 3.5 Procurement
`SS = z·σ·√L` (z = 1.65, about a 95% service level) · `ROP = d·L + SS` · `IP = usable + incoming − outgoing transfers`. If `IP ≤ ROP` (or ROP will be reached within 7 days), order `Q = d·(L + 30) + SS − IP`. Urgency is CRITICAL when IP cannot cover the lead time.

### 3.6 AI assistant (free tech, works offline)
- **Optional Groq LLM** (free tier, OpenAI's open-weight `openai/gpt-oss-120b`; override with `GROQ_MODEL`): enable it by setting `GROQ_API_KEY`. The model gets a compact *fact sheet* built from the analytics and is told to answer only from it.
- **Offline rule engine:** without a key, or if Groq fails or times out, an intent-based responder answers from the same facts, so the feature always works.

## 4. Tech stack (100% free)

| Layer | Choice |
|---|---|
| Backend | Python 3.11, FastAPI, Pydantic v2, Uvicorn |
| Analytics | Pure-Python standard library (no heavy ML deps, fast cold start) |
| LLM (optional) | Groq free API via `httpx` |
| Frontend | Plain HTML, CSS and JavaScript with hand-written SVG charts. No framework, no CDN, no build step |
| Quality | pytest, pytest-cov, ruff (lint and format), GitHub Actions CI |
| Deploy | Render free tier (`render.yaml`) or any Docker host (`Dockerfile`) |

## 5. Project structure

```
app/
├── main.py              # app factory, security headers, static files
├── config.py            # env-driven settings (business rules, Groq, limits)
├── models/schemas.py    # typed domain and API models
├── data/
│   ├── seed.py          # deterministic simulated network (includes the challenge table)
│   └── repository.py    # in-memory repository (swappable for a DB)
├── services/
│   ├── forecasting.py   # Holt + seasonality demand forecast
│   ├── simulation.py    # FEFO stock projection (stockout day + wastage)
│   ├── risk.py          # risk level and score
│   ├── expiry.py        # expiry intelligence
│   ├── geo.py           # distance and transit time
│   ├── redistribution.py# surplus → shortage matcher
│   ├── procurement.py   # reorder-point purchase planning
│   ├── insights.py      # explained, ranked decisions
│   ├── analytics.py     # pipeline orchestrator + version-keyed cache
│   └── assistant.py     # Groq / rule-based assistant
├── api/
│   ├── routes.py        # REST endpoints
│   └── rate_limit.py    # sliding-window limiter
└── static/              # index.html, styles.css, app.js
tests/                   # 96 tests, 99% coverage
```

## 6. Run it locally

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```
Open http://localhost:8000. Interactive API docs are at http://localhost:8000/docs.

Optional LLM answers: copy `.env.example`, set `GROQ_API_KEY` in your shell or on your host, then restart.

### Tests and lint
```bash
pip install -r requirements-dev.txt
pytest --cov=app          # 96 tests, ~99% coverage
ruff check . && ruff format --check .
```

### Deploy (free)
- **Render:** New → Blueprint → pick this repo (uses `render.yaml`). Optionally add `GROQ_API_KEY` in the dashboard.
- **Docker / Cloud Run / Railway / Fly.io:** `docker build -t mediflow . && docker run -p 8000:8000 mediflow`.

## 7. API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | liveness + whether the LLM is enabled |
| GET | `/api/dashboard` | headline KPIs |
| GET | `/api/facilities`, `/api/medicines` | master data |
| GET | `/api/forecasts?facility_id=&risk=` | stockout predictions (light list) |
| GET | `/api/forecasts/{facility}/{medicine}` | full series: history, forecast, projected stock |
| GET | `/api/expiry?facility_id=&within_days=` | batches at risk of expiring |
| GET | `/api/redistribution?facility_id=` | transfer proposals with status |
| POST | `/api/transfers/{id}/decision` | approve / reject (`{"approve": true}`) |
| GET | `/api/procurement?facility_id=` | purchase recommendations |
| GET | `/api/insights?facility_id=&limit=` | ranked, explained decisions |
| POST | `/api/assistant` | `{"question": "...", "facility_id": "FAC-A"}` |

## 8. Quality attributes

**Security**
- Strict Content-Security-Policy (`'self'` only, no inline scripts, no third-party CDNs), `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy`, `Permissions-Policy`.
- Every input is validated: ID regex patterns, bounded numbers, a 500-character question limit, Pydantic request bodies.
- Secrets come only from environment variables. `.env` is git-ignored and the API key is never logged or returned.
- LLM prompt-injection hardening: the user's text is passed as quoted data, the system prompt restricts answers to the supplied facts, and control characters are stripped.
- Per-client rate limit on the assistant, generic 500 responses (no stack traces), `Cache-Control: no-store` on API data, non-root Docker user, CORS off by default.
- The frontend renders all data with `textContent` (no `innerHTML`), so it is XSS-safe.

**Efficiency**
- The full analytics pipeline (58 facility × medicine pairs) runs in about 50 ms and is **cached per data version**. API calls after that are dictionary lookups.
- The list endpoints omit time series. The detail endpoint returns one series.
- GZip compression, and the client caches GET responses in memory.
- No heavy dependencies (no numpy or pandas), a small Docker image and fast cold starts on free hosting.

**Testing:** 96 pytest tests (unit tests per model, scenario tests for the challenge example, API contract and validation tests, security-header tests, rate-limit tests, and mocked Groq success and failure). Coverage is 99% and CI enforces at least 90%.

**Accessibility (WCAG 2.1 AA minded)**
- Skip link, semantic landmarks, one `h1` per view, and focus moves to the heading on navigation.
- Risk is never shown by colour alone: it always has a text label, and the heatmap cells show days.
- Every chart has a text description (`role="img"` + `aria-label`). Tables use captions and `scope`.
- `aria-live` regions announce assistant replies and approval results. `aria-pressed` is set on filters and `aria-current` on navigation.
- Full keyboard support, visible focus rings, 40–44 px touch targets.
- Automatic dark mode, `prefers-reduced-motion`, a responsive layout down to 320 px, and print styles.

## 9. Assumptions

- **Simulated data:** 6 facilities, 10 WHO essential medicines and 90 days of daily consumption with trend, weekly seasonality and noise. It is generated deterministically (fixed seed), so results are reproducible. The repository layer is where a real database or eLMIS feed would plug in.
- Supplier lead times are fixed per medicine. Road distance is estimated as haversine × 1.3, with transit at 250 km/day and a 120 km transfer limit.
- Patient demand is not affected by stockouts (no censored-demand correction).
- Cold-chain medicines can move only between cold-chain-capable facilities. A facility without a cold chain does not stock them.
- Prices are indicative (₹) and used only to prioritise wastage and estimate budgets.
- Approving a transfer records the decision (as a dispatch note would). Physical stock moves are outside the scope of the challenge.
- Data is in memory and resets on restart, which is fine for a demo and keeps it free to host.

## 10. Future work
Persist data (PostgreSQL/SQLite), import from CSV or eLMIS, add role-based login for approvers, add SMS/WhatsApp alerts, and optimise multi-donor routes with linear programming.

---
MIT License. Built for PromptWars.
