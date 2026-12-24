# Dellivery NDR rescue pilot — discovery

## Users and current process

Dellivery's last-mile operations desk and its 40 Gurugram agents manage non-delivery reports (NDRs). The current workflow is a spreadsheet followed by manual outbound calls; roughly 35% of customers are reached, often after the parcel has already entered the return-to-origin (RTO) path. Customers may respond in English, Hindi, Hinglish, or Tamil. The operations lead needs a live queue, full shipment history, safe human takeover, and outcome metrics.

## Problem, scope, and success

The pilot should contact each NDR customer within 30 minutes, clarify the failure, obtain explicit confirmation, and write a supported resolution back to the transport management system (TMS). Supported outcomes are a re-attempt, corrected address, COD-to-prepaid switch, RTO, and opt-out. Re-attempts must be scheduled from today through three days ahead, excluding Sundays. Finance's target is no more than ₹10 per rescued shipment.

The 4-week business targets are RTO below 24% (from 31%), re-attempt success above 70%, and median resolution under two hours. Baseline operational measures should include contact, resolution, rescue, time-to-reach, opt-out, takeover, and confirmed-write rates. Cost is an estimate until real messaging and model-provider usage are connected.

## Proposed solution

FastAPI receives webhooks and polls paginated NDR events because webhook delivery is not reliable. A durable relational store keeps events, conversations, messages, writes, and timeline entries. A fixed state machine gathers details and asks for confirmation; code validates dates, slots, serviceable pincodes, and write permissions before the TMS client acts. TMS calls share per-key rate limiting, retry transient failures with backoff, and reuse a stable idempotency key. A React customer-chat simulator and operations console expose the conversation, filters, metrics, and human takeover.

The local mode uses the supplied 2,000-event fixture and a mock TMS so the whole flow is testable without secrets. Live mode targets the supplied TMS sandbox and accepts deployment secrets through environment variables. AI interpretation is disabled by default. When an operator explicitly enables it, the app sends recent chat text to the configured Anthropic API after partial masking; masking can miss personal details, so enable it only with appropriate authorization and customer disclosure. The model only classifies intent; code still validates actions and asks for confirmation. Phone numbers are masked in the console; message text is not logged. The configured production API must use a password-protected ops console and an allowlisted frontend origin.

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
| Customer PII exposure | No model calls in default mode; optional model mode discloses external processing and masks known PII; masking can miss details; no raw message logging; mask phone in ops UI; keep secrets in environment configuration |
| Delayed first contact | Poll automatically every minute and create the customer conversation immediately on ingest |

## Pilot rollout

Start with one brand and a small order share. Before expanding, review wrong-write rate, time-to-reach, contact and rescue rates, opt-outs, takeovers, TMS failures, and measured cost against the manual desk. Keep the ops team able to take over and document corrections for every wrong write.
