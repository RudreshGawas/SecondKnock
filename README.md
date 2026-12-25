# Dellivery NDR Rescue

Local-first pilot application for handling failed deliveries (NDRs), getting customer-confirmed resolutions, and recording actions in a TMS. Includes a FastAPI backend, a React/Vite chat simulator and ops console, the supplied pilot fixtures, and a mock TMS mode.

## Requirements

- Python 3.11+
- Node.js 20+

## Run locally

1. Copy `.env.example` to `.env`. The defaults use SQLite and the local mock TMS; no external credentials are needed.
2. Start the API:

   ```powershell
   cd backend
   python -m venv .venv
   .venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
   ```

   If the approved local `data\fixtures\ndr_events.jsonl` file is present, the first development start imports its NDR events into `data\ndr_rescue.db`. Pilot fixtures are excluded from source control because they may contain customer personal data.

3. In a second terminal, start the UI:

   ```powershell
   cd frontend
   npm install
   npm run dev
   ```

4. Open `http://localhost:5173/ops` for the operations console or `/chat` for the customer chat simulator. API health is at `http://localhost:8000/health`; interactive API docs are at `/docs`.

The `/chat` page is the WhatsApp-style web chat for this hackathon; no WhatsApp Business account or onboarding is required.

## What works in the pilot

- Separate NDR workflows for all five failure reasons; English, Hindi, Hinglish, and Tamil opening templates.
- Confirmation-gated re-attempt, address, prepaid, and RTO write-backs; an explicit STOP flow and abuse-safe close.
- Day/slot validation, Sunday exclusion, six-digit pincode validation and TMS serviceability check before address write.
- Webhook deduplication and automatic paginated polling; transient TMS retry/backoff, 28-request/minute/key limiter, and idempotency keys.
- One reminder followed by operations handoff, human takeover with localized canned replies, full event timeline + **Audit summary card** (`GET /api/ops/conversations/{id}/audit`), filters (status, reason, brand dropdown, language), **Run reminders** button, **Export CSV** (masked phones only), and summary metrics.
- Dedicated **Analytics** view (`/analytics`, `GET /api/ops/analytics`, `GET /api/ops/tms-health`) showing avoided RTO freight savings (`₹150–₹200`, midpoint `₹175`), net savings & ROI multiple, 6-stage rescue funnel, SLA aging buckets, TMS reliability counters (confirmed, retried, lost-response reconciled, uncertain, pincode checks), breakdowns by reason/language/brand, rule-based insights, and an executive brief endpoint (`POST /api/ops/analytics/ai-brief`, `pii_sent: false`).
- Per-brand rules (`GET`/`PUT`/`DELETE /api/brands/{brand}`) editable from the **Brand rules** modal: `allowed_actions` is enforced at runtime (opt-out is always permitted), while `tone` and `languages` are stored as Phase 2 configuration hooks.
- Zero-LLM-in-chat privacy architecture: live customer messages are handled deterministically inside the backend (`agent.py`) with zero PII leaving the server — supporting greetings, explicit language switches (`"English please"`), negation-aware dates/slots (`"kal nahi, parso, not morning evening"`), out-of-window date & Sunday guidance (`"27/12/2027"`), and Tanglish/Hinglish synonyms.
- Bonus outbound voice-call escalation (`POST /api/ops/conversations/{id}/voice-call`) for non-reply/escalated shipments (dispatches masked payload to `VOICE_CALL_WEBHOOK_URL` if configured, or queues a simulated call).
- Per-conversation customer chat links use random access tokens; chat listing, analytics, brand rules, and sample fixtures require the ops password. Configure `TMS_WEBHOOK_SECRET` before enabling webhook delivery.
- Exact judge eval hooks:
  - `POST /api/eval/conversations` accepts `{"awb", "tms_api_key"}` (reads the NDR from TMS sandbox with that key, unwrapping paginated `GET /v1/ndr?awb=...`) and returns `{"conversation_id", "messages": [{"text"}], ...}`.
  - `POST /api/eval/conversations/{id}/messages` accepts `{"text"}` (reuses the transient per-conversation TMS key in memory) and returns `{"messages": [{"text"}], ...}` after acting and writing back to the TMS.
  - Keep `EVAL_ENABLED=true` on the judge deployment; `APP_ENV=production` does not disable these routes.
- Run the supplied 300-case benchmark with `python scripts\evaluate_samples.py` from `backend` (uses `mock://tms`, skips 2,000-row seeding, freezes clock to Wednesday `2026-12-23` so offsets `0..3` avoid Sunday collisions, reports outcome accuracy + estimated ₹/rescue cost):
  - Current deterministic result: **300/300 (100.0%)**, estimated **₹1.53 / rescue** (unit-cost basis: `COST_PER_MESSAGE_INR=0.35`, `COST_PER_LLM_CALL_INR=0.08`, LLM off).

## Live TMS

The hackathon sandbox gives each API key its own copy of the NDR test data. Create a tenant and key from PowerShell:

```powershell
$tenant = Invoke-RestMethod -Method Post `
  -Uri "https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants" `
  -ContentType "application/json" `
  -Body '{"name":"rudresh-staging"}'
$tenant
```

Copy the returned API key into the backend's local `.env` or hosting-provider secret settings:

```dotenv
TMS_BASE_URL=https://d2fx6o52qv8n2b.cloudfront.net
TMS_API_KEY=<your-sandbox-key>
```

Never commit or share the key. To verify it from PowerShell, substitute the key locally; the command sends it only in the Authorization header:

```powershell
$headers = @{ Authorization = "Bearer <your-sandbox-key>" }
Invoke-RestMethod `
  -Uri "https://d2fx6o52qv8n2b.cloudfront.net/v1/ndr?status=open&page=1&per_page=5" `
  -Headers $headers
```

Set `TMS_BASE_URL` and `TMS_API_KEY` on the backend, then let its poller ingest the sandbox NDRs. Open `/ops`, enter `OPS_PASSWORD`, choose a conversation, and copy its secure customer chat link. Confirm a re-attempt there, then verify one re-attempt in `GET /v1/shipments/{awb}`. The app supplies idempotency keys to prevent duplicate writes. Evaluation calls may also supply a per-request `X-TMS-API-Key` header or `tms_api_key` field; it is used transiently and is not stored in the database.

Keep `EVAL_ENABLED=true` on the judge deployment. In production, pilot fixtures are not seeded automatically; the polling worker ingests the sandbox events. The ops console requires `OPS_PASSWORD`; production refuses ops access if it is missing. Set `FRONTEND_ORIGIN` to the exact deployed UI origin.

## Deployment

- `render.yaml` and `backend/Dockerfile` configure the API and PostgreSQL on Render. Set `TMS_API_KEY`, `OPS_PASSWORD`, and `FRONTEND_ORIGIN` as Render secrets/environment values. Set `TMS_WEBHOOK_SECRET` if using webhooks. Keep the configured `EVAL_ENABLED=true` for judging.
- `frontend/vercel.json` configures the Vite UI. Set the Vercel project root directory to `frontend` and `VITE_API_BASE_URL` to the deployed API URL before building.
- No live deployment is created by this repository: hosting accounts, domain choice, and credentials must be supplied by the operator.

## Tests

```powershell
cd backend
pytest
```

For frontend type-check/build:

```powershell
cd frontend
npm run build
```

## Pilot data and discovery

The original pilot NDR events and labeled conversations are intentionally not included in source control; provide approved local copies in `data/fixtures/` when needed. Discovery assumptions, scope, metrics, and risks are in [docs/discovery.md](docs/discovery.md).
