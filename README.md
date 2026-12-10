# MediFlow: AI Medicine Supply Intelligence

> Predict essential-medicine stockouts **before they happen**, cut expiry wastage, move surplus stock to where it is needed and plan purchases. Every decision is explained, approved by a person, dispatched once and audited.

![tests](https://img.shields.io/badge/tests-147%20passing-brightgreen) ![coverage](https://img.shields.io/badge/coverage-99%25-brightgreen) ![python](https://img.shields.io/badge/python-3.11-blue) ![license](https://img.shields.io/badge/license-MIT-lightgrey)

---

## 1. Chosen vertical

**Healthcare supply chain: "The Last-Mile Healthcare Crisis: Preventing Essential Medicine Stockouts Before They Happen".**

**Persona:** a district health supply officer or pharmacist-in-charge who oversees several facilities (a district hospital, community health centres and primary health centres). Each morning they need to know:

1. Which medicines will run out, where and when?
2. Which stock will expire unused?
3. Can a nearby facility's surplus cover the gap, and is it safe to move?
4. What must be ordered today, and how much?
5. *Why* does the system think so, and what happens if things get worse?

## 2. How the solution maps to the challenge

| Challenge feature | What MediFlow does | Where |
|---|---|---|
| **Predictive stockout intelligence** | Learns daily demand from 90 days of consumption per facility × medicine (Holt's damped-trend smoothing + weekday seasonality), **back-tested** against a naive benchmark. An expiry-aware FEFO stock simulation then finds the exact stockout day. Risk is scored against the supplier lead time. | `services/forecasting.py`, `services/simulation.py`, `services/risk.py` |
| **Medicine expiry intelligence** | The same 120-day simulation (longer than the 90-day expiry window) shows which batches expire before they can be dispensed, and the units and money that will be wasted. Each batch gets an action: *Redistribute*, *Use first (FEFO)* or *Monitor*. | `services/expiry.py` |
| **Smart resource redistribution** | Matches surplus to shortage, most urgent first. It protects the donor's own safety stock, sends earliest-expiring batches first (only as much as the receiver can use before expiry, batch by batch) and respects distance and cold-chain constraints. | `services/redistribution.py` |
| **Intelligent procurement planning** | Reorder-point policy with safety stock from forecast error. Positions count **only approved** transfers, so a pending or rejected proposal never shrinks an order. Each line has urgency, an order-by date, a cost estimate and a reason. CSV export. | `services/procurement.py` |
| **AI decision intelligence** | Every risk becomes an insight with *why* (cover vs lead time, rising trend, expiring stock, clinical criticality), *who is affected*, *recommended actions* and *expected impact*. An LLM assistant (Groq, `openai/gpt-oss-120b`) answers questions grounded only in these facts, with an offline rule engine as fallback. | `services/insights.py`, `services/assistant.py` |
| **Authorised personnel in the loop** | Proposal → **approve / reject** → **dispatch** (moves the batches exactly once) → **audit log** (who, when, note) and a printable **dispatch note**. With `APPROVER_TOKEN` set, decisions need a bearer token. | `data/repository.py`, `api/routes.py` |
| **What-if stress tests** | Demand surge, supplier delay and shelf-life loss sliders plus presets (outbreak, supplier delay, heatwave). The full pipeline reruns on a read-only view and compares against today. | `data/scenario.py`, `services/scenarios.py` |
| **Self-verification** | `GET /api/verify` (and the *System check* screen) checks the live data against nine safety and accuracy rules, including the challenge scenario and a 250 ms performance budget. | `services/verification.py` |

### The challenge's worked example, reproduced

The seed data contains the challenge's exact table (Medicine X = Amoxicillin, Y = ORS, Z = Paracetamol):

| Medicine | Facility A | Facility B | Facility C |
|---|---|---|---|
| X | 5 | 100 | 20 |
| Y | 80 | 10 | 15 |
| Z | 20 | 15 | 120 |

MediFlow then finds:
- **Facility A will run out of Medicine X in about 3 to 4 days.** This is CRITICAL because a new order takes 10 days, so the purchase line is CRITICAL too.
- **Facility B has enough Medicine X**, but a 60-unit batch expires in 25 days and part of it will go unused.
- It proposes **transfer `TR-AMX-BA`**: B's *expiring* units go to A (32 km, 1-day transit, arriving before the stockout). This prevents A's stockout and B's wastage in one move.
- Once a pharmacist **approves** it, A's purchase order shrinks by the incoming units. **Dispatch** moves the batch from B to A, the forecasts update and the audit log records both steps.
- It also finds the mirror cases: **ORS** from A → B (B's demand is rising, as in a diarrhoea season), and **Paracetamol** from C (expiring surplus) → B and A.

Tests assert this end to end: `tests/test_redistribution_procurement.py::test_challenge_scenario_moves_expiring_medicine_x_from_b_to_a` and `tests/test_transfer_lifecycle.py`.

## 3. Approach and logic

```mermaid
flowchart LR
    H[Consumption history<br/>90 days] --> F[Demand forecast<br/>Holt + weekday seasonality<br/>+ 14-day back-test]
    F --> S[FEFO stock simulation<br/>batch-level, expiry-aware]
    B[Batches + expiry] --> S
    S --> R[Stockout risk<br/>cover vs lead time]
    S --> E[Expiry wastage]
    R --> T[Redistribution matcher]
    E --> T
    T --> D{Authorised<br/>approver}
    D -->|approve / reject| P[Procurement plan<br/>net of APPROVED transfers]
    D -->|dispatch| X[Stock moved once<br/>+ audit log]
    X --> S
    R & E & T & P --> I[Explained insights]
    I --> UI[Dashboard, what-if, self-check, AI assistant]
```

### 3.1 Demand forecasting and accuracy
- Weekday seasonal indices `s_d = mean(demand on weekday d) / overall mean`.
- Holt's linear smoothing on the de-seasonalised series (`α = 0.05`, `β = 0.05`) with a **damped trend** (`φ = 0.8`), so a short spike cannot blow up a long forecast. Parameters were chosen by back-testing.
- Forecast `ŷ(t+k) = (level + Σ_{i≤k} φ^i·trend) × s_weekday`, floored at 0.
- **Back-test:** the model is refitted without the last 14 days, and those days are forecast. The error is reported as WAPE (`Σ|error| / Σ actual`) and as skill against a naive "repeat the last 4-week average" benchmark. The result is shown per series and network-wide (`GET /api/forecast-accuracy`, the overview KPI and the self-check). On the simulated network the daily WAPE is about 40% against about 41% for the naive benchmark. Most of that error is irreducible day-to-day noise in small counts, which is why safety stock uses the forecast's residual spread.

### 3.2 FEFO stock simulation (one pass, two answers)
Each day, batches that have expired are removed and recorded as **wastage**. The day's forecast demand is then dispensed from the earliest-expiring batches. The first day with unmet demand is the **stockout day**. Because expiry is taken into account, a shelf full of soon-to-expire stock is *not* counted as safe cover. The 120-day horizon is always longer than the 90-day expiry window, so late-expiring batches are never missed.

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
- Batches move earliest-expiry first, each capped at `receiver demand × (days to expiry − transit days)`, so nothing is sent only to expire at the receiver. The plan is recorded per batch (`allocations`) and debited exactly as planned.
- Constraints: road distance ≤ 120 km (haversine × 1.3 road factor, 250 km/day transit), cold chain at both ends for insulin and oxytocin, minimum 5 units per transfer.

### 3.5 Transfer lifecycle (human in the loop)
`PENDING_APPROVAL → APPROVED | REJECTED → EXECUTED`. Approving or rejecting bumps the data version, so procurement, insights and KPIs update at once. **Dispatch** is allowed only from APPROVED. It moves each allocated batch to the receiver with its original expiry date. It is **idempotent**: a retried request returns `409` and cannot move stock twice. Every step is written to an append-only audit log.

### 3.6 Procurement
`SS = z·σ·√L` (z = 1.65, about a 95% service level) · `ROP = d·L + SS` · `IP = usable + approved incoming − approved outgoing`. If `IP ≤ ROP` (or ROP will be reached within 7 days), order `Q = d·(L + 30) + SS − IP`. Urgency is CRITICAL when IP cannot cover the lead time. A pending transfer is mentioned in the reason ("approving it lowers this order") but never assumed.

### 3.7 What-if scenarios
A `ScenarioRepository` wraps the live data read-only. It scales the demand history, adds supplier delay days and shortens every batch's shelf life. The unchanged pipeline then reruns on it, and the result is compared with today's (`POST /api/scenario`). Results are cached per data version and scenario.

### 3.8 AI assistant (free tech, works offline)
- **Optional Groq LLM** (free tier; default model `openai/gpt-oss-120b`, override with `GROQ_MODEL`). Enable it by setting `GROQ_API_KEY`. The model gets a compact *fact sheet* built from the analytics and is told to answer only from it.
- **Offline rule engine:** without a key, or if Groq fails or times out, an intent-based responder answers from the same facts, so the feature always works.

## 4. Complexity

P = facility × medicine pairs, n = history days, H = horizon days, B = batches, T = transfers.

| Step | Time | Memory |
|---|---|---|
| Forecast + back-test per pair | O(n + H) | O(n + H) |
| FEFO simulation per pair | O(B log B + H·B), with B tiny per pair, so ≈ O(H) | O(B + H) |
| Expiry assessment | O(B log B) | O(B) |
| Redistribution | O(B log B + R·D·L) per medicine (receivers × donors × lots) | O(B) |
| Procurement | O(P log P + T) | O(P) |
| **Full pipeline** | **O(P·(n + H) + B log B)**, about 40–70 ms for 58 pairs, under 3 s for a 500-pair network (tested) | O(P·(n + H)) |
| API reads | O(1) cache hit per data version, then O(P) filtering | — |

## 5. Tech stack (100% free)

| Layer | Choice |
|---|---|
| Backend | Python 3.11, FastAPI, Pydantic v2, Uvicorn |
| Analytics | Pure-Python standard library (no heavy ML dependencies, fast cold start) |
| LLM (optional) | Groq free API (`openai/gpt-oss-120b`) via `httpx` |
| Frontend | Plain HTML, CSS and JavaScript with hand-written SVG charts. No framework, no CDN, no build step |
| Quality | pytest, pytest-cov, ruff, pip-audit, GitHub Actions CI (lint, tests, coverage gate, dependency audit, Docker build and smoke test) |
| Deploy | Render free tier (`render.yaml`) or any Docker host (`Dockerfile`) |

## 6. Project structure

```
app/
├── main.py              # app factory, security headers, static files
├── config.py            # env-driven settings (business rules, Groq, limits, approver token)
├── constants.py         # every fixed modelling constant, named and documented
├── models/schemas.py    # typed domain and API models
├── data/
│   ├── seed.py          # deterministic simulated network (includes the challenge table)
│   ├── repository.py    # in-memory store: decisions, dispatch, audit (swappable for a DB)
│   └── scenario.py      # read-only what-if view + presets
├── services/
│   ├── forecasting.py   # Holt + seasonality forecast and back-test
│   ├── simulation.py    # FEFO stock projection (stockout day + wastage)
│   ├── risk.py          # risk level and score
│   ├── expiry.py        # expiry intelligence
│   ├── geo.py           # distance and transit time
│   ├── redistribution.py# surplus → shortage matcher (per-batch allocations)
│   ├── procurement.py   # reorder-point purchase planning
│   ├── insights.py      # explained, ranked decisions
│   ├── analytics.py     # pipeline orchestrator + version-keyed cache
│   ├── scenarios.py     # what-if comparison
│   ├── verification.py  # live self-check rules
│   └── assistant.py     # Groq / rule-based assistant
├── api/
│   ├── routes.py        # REST endpoints + approver auth
│   └── rate_limit.py    # LRU-bounded sliding-window limiter, trusted client IP
└── static/              # index.html, styles.css, app.js
tests/                   # 147 tests, 99% coverage
```

## 7. Run it locally

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```
Open http://localhost:8000. Interactive API docs are at http://localhost:8000/docs.

Optional settings (see `.env.example`): `GROQ_API_KEY` for LLM answers, and `APPROVER_TOKEN` to require a token for approving and dispatching.

### Tests and lint
```bash
pip install -r requirements-dev.txt
pytest --cov=app          # 147 tests, ~99% coverage
ruff check . && ruff format --check .
pip-audit -r requirements.txt
```

### Deploy (free)
- **Render:** New → Blueprint → pick this repo (uses `render.yaml`). Optionally add `GROQ_API_KEY` and `APPROVER_TOKEN` in the dashboard.
- **Docker / Cloud Run / Railway / Fly.io:** `docker build -t mediflow . && docker run -p 8000:8000 mediflow`.

## 8. API

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | liveness, LLM model, whether approvals are token-protected |
| GET | `/api/dashboard?facility_id=` | headline KPIs (network or one facility) |
| GET | `/api/facilities`, `/api/medicines` | master data |
| GET | `/api/forecasts?facility_id=&risk=` | stockout predictions (light list, with back-test error) |
| GET | `/api/forecasts/{facility}/{medicine}` | full series: history, forecast, projected stock |
| GET | `/api/forecast-accuracy` | network back-test: WAPE, naive WAPE, skill |
| GET | `/api/expiry?facility_id=&within_days=` | batches at risk of expiring |
| GET | `/api/redistribution?facility_id=&status=` | transfer proposals and executed transfers |
| POST | `/api/transfers/{id}/decision` | approve / reject: `{"approve": true, "approver": "Asha Rao", "note": "…"}` 🔒 |
| POST | `/api/transfers/{id}/execute` | dispatch an approved transfer (once) 🔒 |
| GET | `/api/transfers/{id}/dispatch-note` | printable dispatch note (batches, quantities, expiry) |
| GET | `/api/audit?limit=` | decision log, newest first |
| GET | `/api/procurement?facility_id=` | purchase recommendations |
| GET | `/api/insights?facility_id=&limit=` | ranked, explained decisions |
| GET / POST | `/api/scenarios`, `/api/scenario` | what-if presets / run a stress test |
| GET | `/api/verify` | live self-check report |
| POST | `/api/assistant` | `{"question": "...", "facility_id": "FAC-A"}` |

🔒 = requires `Authorization: Bearer <APPROVER_TOKEN>` when the token is configured.

## 9. Quality attributes

### Security controls

| Threat | Control | Where |
|---|---|---|
| Unauthorised approvals | Bearer token (`APPROVER_TOKEN`) checked with a constant-time compare; every decision audited with actor, time and note | `api/routes.py::require_approver`, `data/repository.py` |
| Double dispatch / race | Dispatch only from APPROVED, lock-protected, idempotent (`409` on retry) | `InventoryRepository.execute_transfer` |
| XSS | Strict CSP (`'self'` only, no inline scripts, no CDNs); all data rendered with `textContent` / DOM nodes, never `innerHTML` | `main.py`, `static/app.js` |
| Clickjacking, sniffing, downgrade | `frame-ancestors 'none'`, `X-Frame-Options: DENY`, `nosniff`, HSTS, COOP/CORP, `Referrer-Policy`, `Permissions-Policy`, on **every** response including errors | `main.py::apply_security_headers` |
| Injection / bad input | Pydantic models with ID regexes, bounded numbers, name patterns, 500-char questions, 200-char notes | `models/schemas.py`, `api/routes.py` |
| LLM prompt injection | User text passed as quoted data (delimiter neutralised), control characters stripped, answers restricted to computed facts | `services/assistant.py` |
| Abuse / DoS | Per-client rate limits on the assistant, what-if and self-check; LRU-bounded memory; client IP from the socket, or only the proxy-appended last `X-Forwarded-For` hop when `TRUST_PROXY_HEADERS=true` | `api/rate_limit.py` |
| Information leakage | Generic 500 responses (no stack traces); API key never logged or returned; `Cache-Control: no-store` on API data | `main.py`, `services/assistant.py` |
| Supply chain | Pinned dependencies, `pip-audit` in CI, non-root Docker user (uid 10001), container health check, CORS off by default | `requirements*.txt`, `Dockerfile`, CI |

### Efficiency
- The full pipeline runs in about 40–70 ms and is **cached per data version**. API calls after that are dictionary lookups. What-if results are cached per scenario (bounded LRU).
- List endpoints omit time series; the detail endpoint returns one series. GZip compression; the client caches GET responses in memory and debounces search and slider input.
- No heavy dependencies (no numpy or pandas), a small Docker image and fast cold starts on free hosting. One pooled HTTP client is reused for LLM calls.

### Testing
147 pytest tests at 99% coverage, enforced at ≥ 90% in CI. They cover:
- unit tests per model, and the challenge scenario
- the transfer lifecycle (approve, reject, dispatch-once, audit, dispatch note)
- authorisation, client-IP spoofing, limiter eviction, and headers on error responses
- what-if scenarios, live verification (including detecting injected violations) and back-test accuracy
- the 120-day horizon, and a 500-pair performance test
- mocked Groq success and failure

The same safety rules run live at `GET /api/verify`.

### Accessibility (WCAG 2.1 AA minded)
- Skip link, semantic landmarks, one `h1` per view, focus moves to the heading on navigation, and keyboard shortcuts (`Alt+1…8`).
- Risk is never shown by colour alone: it always has a text label, and the heatmap cells show days. All text pairs meet 4.5:1 contrast.
- Every chart has a text description (`role="img"` + `aria-label`) and a *Show chart data as a table* alternative. Tables use captions and `scope`.
- A single polite live region announces results (selection, approvals, scenario outcomes, checks) without re-reading whole panels. `aria-pressed` is set on filters and `aria-current` on navigation.
- Full keyboard support, visible focus rings and 44 px touch targets. Search keeps focus while filtering, and stale views never overwrite the current one.
- Automatic dark mode, `prefers-reduced-motion`, a responsive layout down to 320 px, and print styles.

## 10. Assumptions

- **Simulated data:** 6 facilities, 10 WHO essential medicines and 90 days of daily consumption with trend, weekly seasonality and noise. It is generated deterministically (fixed seed), so results are reproducible. The repository layer is where a real database or eLMIS feed would plug in.
- Supplier lead times are fixed per medicine. Road distance is estimated as haversine × 1.3, with transit at 250 km/day and a 120 km transfer limit.
- Patient demand is not affected by stockouts (no censored-demand correction).
- Cold-chain medicines can move only between cold-chain-capable facilities. A facility without a cold chain does not stock them.
- Prices are indicative (₹) and used only to prioritise wastage and estimate budgets.
- Dispatch is modelled as instant stock movement at the dispatch moment. Transit days are used to check shelf life and arrival time.
- Without `APPROVER_TOKEN` the app runs in an open demo mode (decisions are still audited and marked "demo mode"). Production deployments should set the token, or put an identity provider in front.
- Data, decisions and the audit log are in memory and reset on restart, which is fine for a demo and keeps it free to host.

## 11. Future work
Persist data and the audit log (PostgreSQL/SQLite), import from CSV or eLMIS, replace the shared token with per-user SSO roles, add SMS/WhatsApp alerts, and optimise multi-donor routes with linear programming.

---
MIT License. Built for PromptWars.
