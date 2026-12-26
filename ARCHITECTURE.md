# Architecture — Dellivery NDR Rescue

Dellivery NDR Rescue automates failed cash-on-delivery (COD) outreach over a WhatsApp-style web chat in **English, Hinglish, Hindi, and Tamil**, validates customer-confirmed resolutions against business and brand rules, writes back idempotently to the TMS, and gives operations full visibility, analytics, and human takeover.

---

## 1. System Overview

```mermaid
flowchart LR
    TMS["Mock / Live TMS Sandbox<br/>(30 rpm, flaky 500s, paginated)"]
    API["FastAPI Backend<br/>(Render Docker)"]
    POLL["Background Worker<br/>(60s poll + reminders)"]
    ORCH["Orchestrator & State Machine<br/>(main.py)"]
    NLU["3-Tier Hybrid NLU<br/>(agent.py + nlu.py + optional llm.py)"]
    DB[("PostgreSQL / SQLite<br/>(SQLAlchemy 2.0)")]
    UI["React + Vite SPA<br/>(Vercel: /ops, /analytics, /chat)"]
    VOICE["Voice Provider Webhook<br/>(optional / simulated)"]
    LLM["Optional Tier-3 LLM<br/>(Gemini / Groq / Ollama / Anthropic)"]

    TMS -- "GET /v1/ndr (paginated)" --> POLL
    TMS -- "POST /api/webhooks/tms<br/>(X-TMS-Webhook-Secret)" --> ORCH
    POLL --> ORCH
    UI -- "HTTPS + CORS<br/>(X-Ops-Password / X-Chat-Token)" --> API
    API --> ORCH
    ORCH <--> NLU
    NLU -. "Only when LLM_ENABLED=true<br/>(masked, no ADDRESS_ISSUE)" .-> LLM
    ORCH <--> DB
    ORCH -- "POST /v1/shipments/{awb}/*<br/>(Idempotency-Key, 28 rpm limiter)" --> TMS
    ORCH -- "GET /v1/pincodes/{pin}" --> TMS
    ORCH -. "Masked payload" .-> VOICE
```

---

## 2. Conversation & 3-Tier Hybrid NLU Pipeline

```mermaid
flowchart TD
    IN["Customer message (POST /chat or /api/eval)"] --> LOCK{"Opted out / resolved /<br/>closed / human / escalated?"}
    LOCK -- Yes --> SILENT["Persist message, no bot reply"]
    LOCK -- No --> LANG["Language stability & explicit switch<br/>(EN / Hinglish / HI / TA + Tanglish)"]
    LANG --> GATE["Safety Gates (0 ms, ₹0)<br/>STOP opt-out · Greeting · Abuse · Refund/discount"]
    GATE --> T1["Tier 1: Deterministic Rules (0 ms, ₹0)<br/>Quick-reply buttons · Dates/slots (no Sundays)<br/>Negation stripping · Segment address parser"]
    T1 -- Matched --> POLICY["Policy Engine<br/>Brand allowed_actions · Pincode check"]
    T1 -- No match --> T2["Tier 2: Local Semantic Matcher (<2 ms, ₹0)<br/>Word + char 3-gram + bigram TF-IDF<br/>Stopwords · negative other/FAQ class · margin >= 0.08"]
    T2 -- "High conf (>= 0.55)" --> POLICY
    T2 -- "Medium (0.28–0.54)" --> DISAMB["Targeted disambiguation<br/>+ localized quick-reply buttons"]
    T2 -- "Low / out-of-scope" --> T3{"LLM_ENABLED=true &<br/>not ADDRESS_ISSUE &<br/>calls < 3?"}
    T3 -- Yes --> LLMGATE["Tier 3: Guarded LLM<br/>PII masked · prompt-injection fence<br/>temp=0 · conf >= 0.7 · URL/OTP/promise filter"]
    T3 -- No --> REDIR["Redirect back (3 strikes -> handed_to_ops)"]
    LLMGATE --> POLICY
    POLICY --> CONF["Explicit Confirmation Gate (state=confirming)"]
    CONF -- "Customer confirms (Yes)" --> WRITE["Idempotent TMS Write-Back"]
```

### Conversation State Machine

```mermaid
stateDiagram-v2
    [*] --> collecting: NDR ingested (opening + quick replies)
    collecting --> confirming: Valid action proposed
    confirming --> collecting: No / invalid date / unserviceable pincode
    confirming --> resolved: Confirmed & TMS write acknowledged
    confirming --> handed_to_ops: TMS write uncertain or pincode API outage
    collecting --> handed_to_ops: 3 off-topic redirects OR 35m no-reply (after 1 reminder at 20m)
    collecting --> closed_refused: Abuse (without delivery intent)
    collecting --> human: Operator clicks Take over
    confirming --> human: Operator clicks Take over
    handed_to_ops --> human: Operator clicks Take over
    human --> collecting: Release to agent (if no pending write)
    human --> resolved: Manual resolve (reattempt / prepaid / address_update / rto)
    collecting --> opted_out: STOP (always overrides takeover)
    confirming --> opted_out: STOP
    human --> opted_out: STOP
```

---

## 3. Idempotent TMS Write-Back & Lost-Response Recovery

Automated tests simulate a TMS that **sometimes drops the HTTP response after a write already succeeded**. Every write follows this protocol in `backend/app/main.py` (`write_action`) and `backend/app/tms.py`:

```mermaid
sequenceDiagram
    participant C as Customer
    participant A as FastAPI Orchestrator
    participant DB as Postgres / SQLite
    participant T as TMS Sandbox

    C->>A: "Yes" (explicit confirmation)
    A->>DB: Persist TmsWrite (status="pending", stable Idempotency-Key)
    A->>T: GET /v1/shipments/{awb}
    alt Already applied in TMS?
        T-->>A: Matches action fields or timeline key
        A->>DB: Mark confirmed (source="existing_tms_timeline")
    else Not yet applied
        A->>T: POST /v1/shipments/{awb}/{action} (Idempotency-Key)
        alt 200 OK
            T-->>A: Success
            A->>DB: Mark confirmed + append timeline event
        else Timeout / 5xx / Lost Response
            A->>T: Reconcile GET /v1/shipments/{awb}
            alt State updated (e.g. PREPAID_PENDING, next_attempt, RTO_CONFIRMED)
                A->>DB: Mark confirmed (source="lost_response_reconciled")
            else Still unconfirmed
                A->>DB: Mark uncertain + state="handed_to_ops" (Retry reuses SAME key)
            end
        end
    end
```

- **Rate limiting:** shared per-API-key sliding window capped at **28 requests/minute** (under the sandbox's 30 rpm limit).
- **Retries:** transient 5xx and network errors retry with exponential backoff + jitter; `429` honors `Retry-After` (numeric seconds or HTTP-date); non-retryable 4xx fails fast.
- **Exact payload compliance:** `payment-mode` sends `{"mode": "prepaid"}`; reconciliation recognizes real sandbox states including `PREPAID_PENDING` / `PAYMENT_LINK_SENT`, `next_attempt`, `address`, `RTO_CONFIRMED`, and `opted_out`.
- **Transient judge key handling:** `POST /api/eval/conversations` reads the NDR from the TMS (unwrapping paginated `GET /v1/ndr?awb=...`) and retains `tms_api_key` strictly in a bounded thread-safe in-memory LRU cache (max 1,000 entries) so follow-up `/messages` calls can write back without ever persisting the key to the database or logs.

---

## 4. Data Model

```mermaid
erDiagram
    ndr_events ||--o| conversations : opens
    conversations ||--o| chat_access_tokens : secured_by
    conversations ||--o{ messages : contains
    ndr_events {
        int id PK
        string ndr_id UK
        string awb UK
        string reason_code
        string language
        json payload
        datetime ingested_at
    }
    conversations {
        string id PK
        string ndr_id FK, UK
        string state
        string language
        string outcome
        json pending_action
        int redirect_count
        bool opted_out
        bool takeover
        bool reminder_sent
        datetime created_at
        datetime updated_at
    }
    chat_access_tokens {
        string conversation_id PK, FK
        string token UK
        datetime created_at
    }
    messages {
        int id PK
        string conversation_id FK
        string sender
        text text
        datetime created_at
    }
    timeline_events {
        int id PK
        string awb
        string event_type
        json payload
        datetime created_at
    }
    tms_writes {
        int id PK
        string idempotency_key UK
        string conversation_id
        string awb
        string action
        json payload
        string status
        int attempts
        datetime created_at
    }
    webhook_receipts {
        int id PK
        string event_key UK
        datetime received_at
    }
    brand_config {
        int id PK
        string brand UK
        string tone
        json allowed_actions
        json languages
    }
```

### Key Code Modules
- `backend/app/main.py` — FastAPI routes, state machine, confirmation gate, `write_action`, polling/reminder loop, ops/eval/brand/demo APIs, CSV export (formula-safe).
- `backend/app/tms.py` — Rate-limited, retrying, idempotent TMS client + `shipment_matches_action()` reconciler.
- `backend/app/agent.py` — Safety detectors (`STOP`, abuse, refund), PII masker, multilingual templates, negation-aware date/slot parser, segment-based Indian address parser.
- `backend/app/nlu.py` — Zero-dependency multilingual TF-IDF cosine matcher (stopwords, negative `other` class, margin check) + localized WhatsApp quick-reply builder.
- `backend/app/llm.py` — Optional guarded Tier-3 LLM adapter (`anthropic`, `gemini`, `groq`, `ollama`, `openai`) with `ADDRESS_ISSUE` hard block and post-filters.
- `backend/app/analytics.py` — ROI, 6-stage rescue funnel, SLA aging, TMS reliability counters, zero-PII insights & executive brief generator.
- `frontend/src/App.tsx` — React/Vite SPA serving `/ops`, `/analytics`, and `/chat`.

---

## 5. Security & Privacy Boundaries

- **Default zero PII egress:** `LLM_ENABLED=false` by default; even when enabled, phone numbers/addresses are masked, `ADDRESS_ISSUE` turns are hard-blocked from leaving the backend, and `<customer_message>` delimiters defend against prompt injection.
- **Zero raw PII logging:** timeline events store metadata only (`language`, `length`, `intent`, `confidence`, `pincode` status, `idempotency_key`); app logs never print message bodies or API keys.
- **Access control:**
  - `/api/ops/*`, `/api/brands/*`, `/api/chat/conversations` list, and `/api/eval/samples` require `X-Ops-Password` (`OPS_PASSWORD` mandatory in production).
  - Customer chat endpoints require per-conversation random `X-Chat-Token` (delivered in URL fragment `#token=...`).
  - `/api/webhooks/tms` requires `X-TMS-Webhook-Secret` with constant-time comparison and deduplicates via `webhook_receipts`.
  - `/api/ops/export.csv` masks phones and neutralizes spreadsheet formula injection (`=`, `+`, `-`, `@`).

---

## 6. Key Engineering Trade-Offs

| Decision | Trade-off | Rationale |
|---|---|---|
| **Deterministic rules + TF-IDF matcher instead of PyTorch `IndicBERT` / always-on LLM** | Less flexible on rare creative slang without Tier-3 enabled | Sub-10 ms latency, **~₹1.53/rescue** (vs ₹10 ceiling), zero third-party PII egress, fits Render's 512 MB free tier with no OOM risk. `nlu.classify_intent()` can swap in `IndicBERT` on a private VPC in Phase 2. |
| **Separate Render Docker backend + Vercel static frontend** | Two hosting configs instead of one | Background polling worker (`asyncio`), in-memory transient eval key cache, and 28 rpm limiter require a persistent Python process rather than serverless functions. |
| **PostgreSQL in prod, SQLite locally** | `brand` filter runs after SQL query fetch to stay cross-dialect safe | Keeps local dev zero-config while using managed Postgres (Supabase/Render) in production; works well for pilot volumes (2,000+ rows). |
| **In-memory eval key cache (`OrderedDict`, max 1,000)** | Cleared on container restart | Prevents storing judge/sandbox `tms_api_key` values in the database. |
| **`BrandConfig.allowed_actions` enforced now; `tone`/`languages` stored only** | Custom brand voice copy not yet auto-rewritten | Right 5-day scoping trade-off: runtime policy safety ships first, copy templating follows in Phase 2. |
| **Built-in `/chat` simulator instead of live WhatsApp Business onboarding** | No live Meta webhook delivery | Explicitly sanctioned for the hackathon; zero BSP approval wait, supports interactive quick-reply buttons immediately. |
| **Simulated voice-call escalation fallback (`VOICE_CALL_WEBHOOK_URL`)** | No real PSTN call without provider credentials | Ready to plug into Exotel/Twilio webhook while working live out of the box with full timeline auditing. |
