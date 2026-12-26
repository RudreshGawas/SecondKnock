# Dellivery NDR Rescue

Pilot application for rescuing failed cash-on-delivery (COD) deliveries over a WhatsApp-style web chat in **English, Hinglish, Hindi, and Tamil**, confirming resolutions with customers, and writing outcomes back idempotently to the TMS — with a full operations console, ROI analytics dashboard, and audit trail.

- **Live Ops Console:** https://second-knock-smoky.vercel.app/ops
- **Live Analytics Dashboard:** https://second-knock-smoky.vercel.app/analytics
- **Live Customer Chat Simulator:** https://second-knock-smoky.vercel.app/chat
- **Live Backend API:** https://secondknock-5xo8.onrender.com (health: `/health`, docs: `/docs`)
- **Discovery Note:** [docs/discovery.md](docs/discovery.md)
- **Architecture & Data Model:** [ARCHITECTURE.md](ARCHITECTURE.md)

*(Note: on Render's free tier, the backend may sleep after ~15 min of idle and take ~30–50s to wake on the first request.)*

---

## Test Logins & Reviewer Access

No infrastructure secrets (`TMS_API_KEY`, `DATABASE_URL`, `TMS_WEBHOOK_SECRET`, or LLM keys) are committed to this repository.

- **Deployed Ops Console / Analytics / Chat list (demo-only login):**
  - URL: https://second-knock-smoky.vercel.app/ops
  - Ops password (`OPS_PASSWORD`): `dellivery-pilot-2026` *(dedicated hackathon sandbox demo password — rotate/disable after 31 Jan 2027)*
  - Click **Sign in** in the top-right header (or **Enter Ops password** in the locked card).
- **Automated judge eval hooks (no ops password required when `EVAL_ENABLED=true`):**
  - `POST https://secondknock-5xo8.onrender.com/api/eval/conversations` with `{"awb": "<sandbox-awb>", "tms_api_key": "<tenant-key>"}` → returns `{"conversation_id": "...", "messages": [{"text": "..."}], ...}`
  - `POST https://secondknock-5xo8.onrender.com/api/eval/conversations/{id}/messages` with `{"text": "<customer reply>"}` → returns `{"messages": [{"text": "..."}], ...}` after acting and writing back to the TMS.
- **Local development:** Leaving `OPS_PASSWORD` blank in `.env` allows open local access on `http://localhost:5173/ops`.

---

## Feature Status

| Requirement | Status | Summary |
|---|---|---|
| **M1** Discovery note (`docs/discovery.md`) | ✅ Done | ≤2 pages: users, current process, measurable targets, scope/non-scope, risks, week-1 rollout, wrong-reschedule playbook. |
| **M2** TMS integration | ✅ Done | Retries + exponential backoff, `Retry-After` (seconds & HTTP-date), 28 rpm/key rate limiter, multi-format pagination, `Idempotency-Key`, lost-response reconciliation against live sandbox fields (`PREPAID_PENDING`, `next_attempt`, `address`, `RTO_CONFIRMED`, `opted_out`). |
| **M3** Conversation agent | ✅ Done | All 5 failure reasons, `en`/`hinglish`/`hi`/`ta` (+ Tanglish), explicit confirmation gate, 1 reminder (20m) → ops handoff (35m), polite abuse close, WhatsApp-style quick-reply buttons, targeted missing-field prompts, multi-intent refund+schedule, negation-aware date/slot parsing, segment-based address parser. |
| **M4** Write-back & timeline | ✅ Done | Confirmed writes for re-attempt, address update, prepaid (`{"mode": "prepaid"}`), RTO, and opt-out; full per-shipment timeline + **Audit summary card** (`GET /api/ops/conversations/{id}/audit`). |
| **M5** Ops console | ✅ Done | Live queue with status/reason/brand/language filters, mobile-responsive layout, human takeover + 5 localized canned replies, **manual resolve** (`POST /api/ops/conversations/{id}/resolve`), **Retry TMS write**, **Run reminders**, **Export CSV**, **`+ New test chat`**, and `/analytics` (ROI, freight savings, 6-stage funnel, SLA aging, TMS health, NLU misses loop). |
| **M6** Safety | ✅ Done | Zero PII egress by default (`LLM_ENABLED=false`), PII masking in prompts/logs/UI/CSV, CSV formula-injection neutralization, zero refund/discount promises, `STOP` (incl. `"dont message me again"`) overrides takeover, prompt-injection/OTP/URL redirect guards. |
| **G1** Eval harness & ₹/rescue | ✅ Done | `backend/scripts/evaluate_samples.py`: **300/300 (100.0%)**, perfect diagonal confusion matrix, estimated **₹1.53 / rescue** (vs ₹10 ceiling). |
| **G2** Brand config | ✅ Partial (core live) | `GET`/`PUT`/`DELETE /api/brands/{brand}` + Brand rules modal. `allowed_actions` is enforced at runtime (opt-out always allowed); `tone` and `languages` are stored as Phase 2 configuration hooks. |
| **Bonus** Pincode serviceability check | ✅ Done | Live `GET /v1/pincodes/{pin}` check before confirmation and before write; TMS outage escalates safely instead of falsely rejecting valid pincodes. |
| **Bonus** Hindi & Tamil script replies | ✅ Done | Native Devanagari (`hi`) and Tamil (`ta`) script templates, confirmations, reminders, handoffs, and quick-reply buttons. |
| **Bonus** Outbound voice call | ✅ Done | `POST /api/ops/conversations/{id}/voice-call` (blocks opted-out customers; dispatches masked payload to `VOICE_CALL_WEBHOOK_URL` or queues simulated call). |
| **Phase 2 (not yet built)** | 🔜 Planned | Live WhatsApp Business BSP onboarding, private-VPC `IndicBERT` / `LaBSE` model behind `nlu.classify_intent()`, real voice-call callback webhook, automated weekly NLU retraining job. |

---

## Requirements & Local Setup

- Python 3.11+
- Node.js 20+

1. Copy `.env.example` to `.env`. Defaults use SQLite and the local mock TMS (`mock://tms`) — no external credentials required.
2. Start the backend API:

   ```powershell
   cd backend
   python -m venv .venv
   .venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
   ```

   If `data\fixtures\ndr_events.jsonl` is present locally, the first development startup imports it into `data\ndr_rescue.db`. Pilot fixtures are gitignored because they may contain customer PII.

3. In a second terminal, start the frontend:

   ```powershell
   cd frontend
   npm install
   npm run dev
   ```

4. Open `http://localhost:5173/ops`, `/analytics`, or `/chat`. API health is at `http://localhost:8000/health` and OpenAPI docs at `/docs`.

---

## Environment Variables (`.env.example`)

| Variable | Required | Purpose |
|---|---|---|
| `APP_ENV` | Yes | `development` or `production` (production enforces `OPS_PASSWORD` and disables fixture seeding). |
| `DATABASE_URL` | Yes | SQLite URL locally or PostgreSQL URI in production (`postgres://` and `postgresql://` both supported). |
| `TMS_BASE_URL` | Yes | `mock://tms` locally or `https://d2fx6o52qv8n2b.cloudfront.net` for the sandbox. |
| `TMS_API_KEY` | Live mode | Sandbox API key for background polling (never commit). |
| `TMS_WEBHOOK_SECRET` | Optional | Shared secret validating `X-TMS-Webhook-Secret` on `/api/webhooks/tms`. |
| `OPS_PASSWORD` | Prod | Password protecting `/api/ops/*`, `/api/brands/*`, `/api/chat/conversations`, and `/api/eval/samples`. |
| `EVAL_ENABLED` | Yes (judging) | Keeps `/api/eval/conversations` hooks enabled even when `APP_ENV=production`. |
| `POLL_INTERVAL_SECONDS` | Optional | Background poll cadence (default `60`, floor `15`). |
| `FRONTEND_ORIGIN` | Prod | Exact Vercel origin allowlisted by CORS (no trailing `/`). |
| `VITE_API_BASE_URL` | Frontend | Deployed backend base URL (set in Vercel; never `localhost` in production). |
| `LLM_ENABLED` | Optional | Defaults to `false` (zero third-party egress). Set `true` with `LLM_PROVIDER` (`gemini`/`groq`/`ollama`/`openai`/`anthropic`) and `LLM_API_KEY` to enable guarded Tier-3 fallback (never sends `ADDRESS_ISSUE`). |
| `VOICE_CALL_WEBHOOK_URL` | Optional | Outbound voice provider URL; if empty, voice-call escalation runs in simulated mode. |

---

## Verification & Benchmarks

```powershell
cd backend
pytest -v                        # 58 passed (agent, NLU, TMS retries, eval contract, safety, analytics, manual resolve)
python scripts\evaluate_samples.py  # 300/300 (100.0%), perfect diagonal confusion matrix, ~₹1.53/rescue
```

```powershell
cd frontend
npm run build                    # TypeScript check (tsc -b) + Vite production build
```

### Live TMS Sandbox Quick Test

Create a throwaway sandbox tenant key from PowerShell:

```powershell
$tenant = Invoke-RestMethod -Method Post `
  -Uri "https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants" `
  -ContentType "application/json" `
  -Body '{"name":"reviewer-check"}'
$tenant.api_key
```

---

## Deployment

- **Backend (Render Docker):** [render.yaml](render.yaml) and [backend/Dockerfile](backend/Dockerfile) — build from repo root (`Dockerfile Path: backend/Dockerfile`, blank Root Directory). Set `EVAL_ENABLED=true`, `APP_ENV=production`, `DATABASE_URL`, `TMS_BASE_URL`, `TMS_API_KEY`, `OPS_PASSWORD`, and `FRONTEND_ORIGIN`.
- **Frontend (Vercel):** [frontend/vercel.json](frontend/vercel.json) — Root Directory `frontend`, env var `VITE_API_BASE_URL=https://<render-api>`, SPA rewrites for `/chat`, `/ops`, and `/analytics`.

---

## AI Usage Log

Development of this repository used an AI coding assistant (Google Antigravity) for:
- Auditing existing backend/frontend code against the live TMS sandbox schema and hackathon rubric.
- Fixing TMS integration bugs (`payment-mode {"mode": "prepaid"}`, paginated `GET /v1/ndr?awb=...` unwrapping, `PREPAID_PENDING` lost-response reconciliation, multi-format pagination).
- Building and debugging the local TF-IDF intent matcher (`nlu.py`), quick-reply buttons, analytics/ROI engine (`analytics.py`), Audit summary card, manual ops resolution, multi-provider guarded Tier-3 adapter (`llm.py`), and mobile UI fixes.
- Writing and running pytest regression/red-team tests (`58/58` passing), the 300-sample evaluation harness (`300/300`), live sandbox smoke tests, and drafting `ARCHITECTURE.md` / documentation updates.
- All code, safety constraints, live deployment configuration, and final verification were reviewed and approved by the author.
