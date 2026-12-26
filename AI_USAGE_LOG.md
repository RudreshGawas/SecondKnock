# AI Usage Log — Dellivery NDR Rescue

Transparent record of how AI coding tools were used to design, audit, debug, test, and document **Dellivery NDR Rescue** (`SecondKnock`), including human oversight, bugs caught, rejected approaches, and verification evidence.

---

## 1. Tools Used

| Tool / Model | Role | Where Used |
|---|---|---|
| **Google Antigravity** (AI coding assistant & browser QA subagent) | Codebase auditing, bug fixing, architecture/doc drafting, test authoring, live sandbox smoke testing, desktop/mobile visual QA | Backend (`backend/app/*`, `backend/tests/*`, `backend/scripts/*`), Frontend (`frontend/src/*`, `frontend/vercel.json`), Docs (`ARCHITECTURE.md`, `README.md`, `docs/discovery.md`, `AI_USAGE_LOG.md`) |
| **Runtime Customer-Facing Chat Agent** | **No external LLM enabled by default (`LLM_ENABLED=false`)** — uses deterministic rules (`agent.py`) + local TF-IDF cosine matcher (`nlu.py`) | Live production deployment (`https://secondknock-5xo8.onrender.com`) |

---

## 2. Privacy & Security Guardrails During AI-Assisted Development

- **No customer PII, live credentials, or `.env` secrets** were committed to Git or shared in docs/logs (`git log -p --all` verified clean).
- All live TMS smoke tests used **throwaway sandbox tenants** (`POST /v1/sandbox/tenants`).
- Production ops password was **never** committed; only a dedicated, disposable hackathon demo login (`dellivery-pilot-2026`, marked to rotate after 31 Jan 2027) is documented in `README.md`.
- Pilot fixtures (`data/fixtures/ndr_events.jsonl`, `data/fixtures/sample_conversations.jsonl`) remain `.gitignore`d.
- Browser QA subagents were **never** given passwords or secrets; authenticated API QA ran separately via header-authenticated scripts without logging secrets.

---

## 3. Session-by-Session & Commit Breakdown

| Date | Commit(s) | AI-Assisted Work | Human Review & Direction |
|---|---|---|---|
| **2026-12-24** | `f8d5a75` → `11371a7` | Initial FastAPI + React/Vite scaffold, mock/live TMS client, initial agent state machine, code-review safety fixes, optional LLM hook | Author created repo, supplied client brief/kick-off transcript/fixtures, configured Render/Vercel/Supabase environment |
| **2026-12-25** | `add30b5` | Full audit against live CloudFront TMS sandbox schema; fixed `payment-mode {"mode": "prepaid"}`, paginated `GET /v1/ndr?awb=...` unwrapping, `PREPAID_PENDING` / `next_attempt` / `RTO_CONFIRMED` lost-response reconciliation, judge eval hook contract (`{"awb", "tms_api_key"}` + transient in-memory key cache), immediate pincode check + outage escalation, Hindi/Tamil off-topic guard, Sunday follow-up handling, brand config CRUD/enforcement, bonus voice-call endpoint, ops metrics, `evaluate_samples.py` harness (300/300) | Author approved running live throwaway-tenant sandbox smoke tests and pushing verified changes |
| **2026-12-25** | `51090cd` | Fixed CSS Grid scroll (`min-height: 0`), 3-row filter bar (`display: grid`), `ESCALATED` badge overlap, Brand Rules modal checkbox sizing, N+1 token query on `GET /api/chat/conversations`; added zero-LLM NLU upgrades (greetings, explicit language switch, negation-aware date/slot parsing, Hinglish/Tanglish synonyms), out-of-window date guidance (`27/12/2027`), localized handoff messages, zero-PII `analytics.py`, `/analytics` dashboard, Audit summary card, `Run reminders`, formula-safe CSV export, canned replies; reopened 25 escalated demo chats | Author tested live in browser, caught scroll/filter/date/language/checkbox/escalation UX issues via screenshots, and explicitly chose **zero-LLM-in-chat** privacy posture for analytics |
| **2026-12-25** | `523f014` | Removed unused LLM vars from `.env.example`; added missing `/analytics` SPA rewrite in `frontend/vercel.json` | Author requested removing LLM vars from `.env.example` and guided Render + Vercel deployment setup |
| **2026-12-25** | `e523996` | Post-deploy judge audit + authenticated live API audit: fixed `"dont message me again"` `STOP` bypass, `COD_NOT_READY` slot priority (`"cash nahi hai, kal morning"` → `reattempt`), comma-less Hinglish `"ke paas"`, Tanglish `"pakkathil"` / `"naalai kaalai"`, `"salary 1st ko"` deferral, **`brand` filter applied after `LIMIT`** (`Bewakoof`: 5 → 196 rows), `postgres://` URL rewrite, CSV formula neutralization, `390px` mobile overflow, toast overlap, `/chat` mobile unlock card, auth-gate UI (`Sign in`), stale LLM refs in `render.yaml`/`discovery.md` | Author requested strict judge review + live authenticated audit before fixing |
| **2026-12-25** | `e352896` | Built `backend/app/nlu.py`: pure-Python word + char 3-gram + bigram TF-IDF cosine matcher with calibrated confidence routing (`>=0.55` match, `0.28–0.54` forced-choice disambiguation), WhatsApp-style localized `quick_replies` buttons in `/chat`, and `GET /api/ops/nlu-misses` learning-loop card on `/analytics` | Author questioned how chatbots handle arbitrary text without hardcoding every sentence and approved upgrading the core NLU + button UX |
| **2026-12-25** | `bc02955` | Added `POST /api/ops/demo-chat` + `+ New test chat` (reason & language selectors) in `/chat`; reopened 25 demo chats | Author flagged that auto-escalation locked old pilot rows during testing |
| **2026-12-25** | `cd1fef8`, `bdefbd5` | Added `missing_address_reply()` (acknowledges house no + pincode, asks *only* for landmark) and `missing_reattempt_reply()` (acknowledges day, asks *only* for slot + 3 slot buttons) | Author caught both generic re-prompts from live chat screenshots |
| **2026-12-26** | `9988e56` | Senior NLP audit (36-case empirical probe) + **Option A**: segment-based `parse_address()` (landmark-first & middle-landmark), colloquial slots (`"after 6"`, `"after lunch"`, `"between 4pm and 6pm"`, `"X baje"`), `\bdeliver\b` word-boundary fix (`"wrong item delivered"`), stopwords + `other`/FAQ negative class + margin check (`top1 - top2 >= 0.08`) in `nlu.py`, multi-intent refund+schedule reply, multi-provider guarded Tier-3 `llm.py` (`gemini`, `groq`, `ollama`, `openai`, `anthropic`, `ADDRESS_ISSUE` hard-blocked, `max_calls=3`, URL/OTP/promise filter) | Author asked for a senior NLP review and selected **Option A** |
| **2026-12-26** | `13cf49a` | Live Senior QA + red-team prompt-injection suite (39 live checks + mobile/desktop browser QA): fixed `/health` & `analytics.py` checking `ANTHROPIC_API_KEY` instead of `llm._active_api_key()`, guarded interrogative `"Is it safe to pay online?"`, enabled `prepaid`/`rto` → `reattempt` switching on `"no, Monday evening"`, added phishing/OTP/prompt-injection redirect guard | Author updated environment, redeployed, and requested full QA + prompt-injection evaluation |
| **2026-12-26** | `5515d0e` | Kept `Retry TMS write` visible after `Take over` (`state="human"`), added `POST /api/ops/conversations/{id}/resolve` + 1-click **Manual resolve** bar (`Rescued (Re-attempt)`, `Mark Prepaid`, `Address Fixed`, `Confirm RTO`), expanded localized canned replies (`Payment link sent`, `Re-attempt confirmed`) | Author caught missing manual-resolution workflow via screenshot |
| **2026-12-26** | `59103eb`, `b4fb394` | Authored `ARCHITECTURE.md` (system, NLU, state machine, TMS recovery sequence, ER diagram, trade-offs); updated `README.md` with live links, demo-only `OPS_PASSWORD`, feature status table, and AI log summary | Author reviewed submission form checklist and chose demo-only password for reviewers |

---

## 4. Notable AI Mistakes / Proposals Rejected or Corrected

- **Rejected heavy PyTorch/transformer models (`IndicBERT` / `LaBSE`) for Render Free Tier:** Would exceed 512 MB RAM and risk OOM crashes during judging. Replaced with pure-Python TF-IDF char/word n-gram cosine similarity (`<2 ms`, 0 extra deps).
- **Rejected free-form LLM chat:** Never allowed an LLM to write directly to the TMS or reply freely without safety checks, confirmation gates, and PII masking. Kept `LLM_ENABLED=false` as the safe default.
- **Caught & fixed AI-introduced regressions via automated tests and empirical probes:**
  - Early `nlu.py` prototype triggered false `rto:0.386` on `"please"`, `refund:0.456` on `"what is the price?"`, and `prepaid:0.457` on `"can I open the package before paying?"` — fixed via stopwords, `other` negative class, and margin check (`top1 - top2 >= 0.08`).
  - Early `cash nahi` synonym misclassified `"abhi cash nahi hai bhai, kal morning le lunga"` as `prepaid` instead of `reattempt` — fixed by prioritizing explicit day/slot parsing.
  - Early `health` endpoint only checked `ANTHROPIC_API_KEY` after adding Gemini/Groq/Ollama — fixed to check `llm._active_api_key()`.
  - Early Render deployment failed because Render expected `Dockerfile` at root instead of `backend/Dockerfile` — fixed in Render service settings.
  - Early `test_api.py` / `test_review_regressions.py` assumed `"tomorrow"` wasn't Sunday — fixed by freezing `today_ist` to Wednesday `2026-12-23` inside deterministic tests.

---

## 5. Verification Evidence

| Check | Result |
|---|---|
| **Backend unit, regression, safety & integration tests** (`pytest -v`) | **58 / 58 passed** |
| **300-sample evaluation harness** (`backend/scripts/evaluate_samples.py`) | **300 / 300 (100.0%)**, perfect diagonal confusion matrix, **~₹1.53 / rescue** (estimated) |
| **36-case adversarial NLP probe** | Eliminated all P0 false positives (`please`, FAQ price, open-box, `wrong item delivered`, landmark-first address, `after 6`) |
| **Frontend TypeScript + Vite build** (`npm run build`) | **Passed** cleanly (`dist/` bundle) |
| **Live CloudFront TMS sandbox smoke test** (throwaway tenant) | `prepaid` (`PREPAID_PENDING`), `reattempt` (`next_attempt`), `address_update` (reject `560001` / `403505`, accept `400013` / `560038`), `rto` (`RTO_CONFIRMED`), `STOP` (`opted_out: true`) — **all passed** |
| **Live production QA** (`second-knock-smoky.vercel.app` + `secondknock-5xo8.onrender.com`) | Desktop (`1280×800`) & mobile (`390×844`) **5/5 UI checks passed**; **10/10** prompt-injection/safety red-team checks safe; CORS preflight & all SPA routes (`/`, `/ops`, `/analytics`, `/chat`) **200 OK** |
| **Git secret scan** (`git log -p --all`) | **0** leaked passwords, API keys, or DB URLs |
