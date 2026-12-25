# Dellivery NDR rescue pilot — discovery

## Users and current process

Dellivery's last-mile operations desk and its 40 Gurugram agents manage non-delivery reports (NDRs). The current workflow is a spreadsheet followed by manual outbound calls; roughly 35% of customers are reached, often after the parcel has already entered the return-to-origin (RTO) path. Customers may respond in English, Hindi, Hinglish, or Tamil. The operations lead needs a live queue, full shipment history, safe human takeover, and outcome metrics.

## Problem, scope, and success

The pilot should contact each NDR customer within 30 minutes, clarify the failure, obtain explicit confirmation, and write a supported resolution back to the transport management system (TMS). Supported outcomes are a re-attempt, corrected address, COD-to-prepaid switch, RTO, and opt-out. Re-attempts must be scheduled from today through three days ahead, excluding Sundays. Finance's target is no more than ₹10 per rescued shipment.

The 4-week business targets are RTO below 24% (from 31%), re-attempt success above 70%, and median resolution under two hours. Baseline operational measures should include contact, resolution, rescue, time-to-reach, opt-out, takeover, and confirmed-write rates. Cost is an estimate until real messaging and model-provider usage are connected.

## Proposed solution

FastAPI receives webhooks and polls paginated NDR events because webhook delivery is not reliable. A durable relational store keeps events, conversations, messages, writes, and timeline entries. A fixed state machine gathers details and asks for confirmation; code validates dates, slots, serviceable pincodes, and write permissions before the TMS client acts. TMS calls share per-key rate limiting, retry transient failures with backoff, and reuse a stable idempotency key. A React customer-chat simulator and operations console expose the conversation, filters, metrics, and human takeover.

The local mode uses the supplied 2,000-event fixture and a mock TMS so the whole flow is testable without secrets. Live mode targets the supplied TMS sandbox and accepts deployment secrets through environment variables. **Zero-LLM-in-chat privacy decision:** customer chat messages stay strictly inside our backend using a deterministic multilingual state machine (300/300 on pilot samples, ~₹1.53/rescue, sub-10 ms, zero third-party PII egress) to satisfy Legal's rule against sending phone numbers or addresses to external AI logs. Optional AI is reserved strictly for anonymized, aggregate analytics briefs (`POST /api/ops/analytics/ai-brief`, `pii_sent: false`). Phone numbers are masked in the console and CSV exports; message text is not logged. Brand rules (`BrandConfig`) actively enforce `allowed_actions` at runtime (`STOP` opt-out is always allowed); `tone` and `languages` are stored as editable configuration hooks for Phase 2 copy customization. The configured production API must use a password-protected ops console and an allowlisted frontend origin.

## Hackathon channel and out of scope

The built-in `/chat` page provides the WhatsApp-style web chat required for the hackathon; WhatsApp Business setup or onboarding is not required. Payment collection (the TMS owns the payment link), complex identity/role management, model training, refund or discount handling, and automatic RTO reversal remain out of scope.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Duplicate re-attempt after a lost response | Persist intent before send, stable idempotency key, shipment timeline check, confirmation only on acknowledged write |
| Wrong date, address, or intent | Ask for explicit confirmation; validate date, slot, and pincode before write; keep the shipment timeline |
| STOP mistaken for abuse | Match explicit opt-out phrases before other intent handling; do not treat “stop wasting my time” as opt-out |
| TMS outage or rate limiting | Poll in pages; cap calls at 28/minute/key; honor `Retry-After`; retry timeouts and 5xx only |
| Language or extraction uncertainty | Approved templates, ask again rather than infer, and support human takeover |
| Customer PII exposure | Zero LLM calls in live chat path; optional executive brief sends aggregate stats only (`pii_sent: false`); no raw message logging; mask phone in ops UI and CSV exports; neutralize CSV formulas; keep secrets in environment configuration |
| Delayed first contact | Poll automatically every minute and create the customer conversation immediately on ingest |

## Pilot rollout & week-1 metrics

Start with one brand and a small order share (10–20% of COD NDRs). Measure in week 1:
- **Delivery outcome**: RTO %, re-attempt success %, rescued shipment count, confirmed RTO count.
- **Funnel & speed**: time-to-first-contact (<30 min), contact rate, resolution rate, median time-to-resolve (<2 h).
- **Safety & quality**: wrong-write rate (target <0.5%), opt-out rate, human takeover rate, TMS write failure/uncertain-write rate, brand-policy blocks.
- **Unit economics**: estimated ₹ cost per rescued shipment (₹0.35/outbound message + ₹0.08/LLM call when enabled; benchmarked at ~₹1.53/rescue in deterministic mode vs Finance's ₹10 ceiling). Actual WhatsApp/BSP and LLM invoices replace estimates once live.

## Wrong-reschedule investigation playbook (ops head walkthrough)

1. Open the shipment in `/ops` and inspect **Shipment timeline** (`ndr_ingested` → `conversation_opened` → `customer_replied` → `action_proposed` → `tms_write_attempted` → `reattempt`).
2. Verify the exact customer confirmation message, the parsed date/slot (IST calendar date, Sunday exclusion), and the `Idempotency-Key`.
3. Reconcile against `GET /v1/shipments/{awb}` to confirm whether the issue was a mis-parsed intent, a stale customer reply, or a lost-response retry.
4. Use **Take over** to apologise and reconfirm the right slot with the customer, update the TMS manually if needed, and add any missed phrasing to `scripts/evaluate_samples.py` so the regression stays fixed.
