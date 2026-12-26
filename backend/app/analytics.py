from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from . import llm
from .config import (
    COST_PER_LLM_CALL_INR,
    COST_PER_MESSAGE_INR,
    LLM_ENABLED,
)
from .models import Conversation, Message, NdrEvent, TimelineEvent, TmsWrite, WebhookReceipt

RTO_FREIGHT_LOW_INR = 150.0
RTO_FREIGHT_HIGH_INR = 200.0
RTO_FREIGHT_MID_INR = 175.0


def _norm_dt(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _pct(num: int, den: int) -> float:
    return round(num / den * 100.0, 1) if den else 0.0


def _median_minutes(samples: list[float]) -> float | None:
    return round(statistics.median(samples), 1) if samples else None


def build_tms_health(db: Session) -> dict[str, Any]:
    total_writes = db.scalar(select(func.count(TmsWrite.id))) or 0
    confirmed_writes = db.scalar(select(func.count(TmsWrite.id)).where(TmsWrite.status == "confirmed")) or 0
    uncertain_pending = db.scalar(select(func.count(TmsWrite.id)).where(TmsWrite.status.in_(["pending", "uncertain"]))) or 0
    retried_recovered = (
        db.scalar(select(func.count(TmsWrite.id)).where(TmsWrite.status == "confirmed", TmsWrite.attempts > 1)) or 0
    )
    webhook_receipts = db.scalar(select(func.count(WebhookReceipt.id))) or 0

    events = db.scalars(
        select(TimelineEvent).where(
            TimelineEvent.event_type.in_([
                "reattempt", "address_update", "prepaid", "rto", "opt_out",
                "pincode_checked", "voice_call_requested", "brand_policy_blocked",
                "tms_write_uncertain",
            ])
        )
    ).all()

    lost_response_reconciled = 0
    existing_timeline_reconciled = 0
    pincode_checks = 0
    pincode_unserviceable = 0
    pincode_unavailable = 0
    voice_calls_requested = 0
    brand_policy_blocks = 0
    uncertain_events = 0

    for ev in events:
        payload = ev.payload if isinstance(ev.payload, dict) else {}
        if ev.event_type in {"reattempt", "address_update", "prepaid", "rto", "opt_out"}:
            src = payload.get("source")
            if src == "lost_response_reconciled":
                lost_response_reconciled += 1
            elif src == "existing_tms_timeline":
                existing_timeline_reconciled += 1
        elif ev.event_type == "pincode_checked":
            pincode_checks += 1
            status = payload.get("status")
            if status == "unserviceable":
                pincode_unserviceable += 1
            elif status == "unavailable":
                pincode_unavailable += 1
        elif ev.event_type == "voice_call_requested":
            voice_calls_requested += 1
        elif ev.event_type == "brand_policy_blocked":
            brand_policy_blocks += 1
        elif ev.event_type == "tms_write_uncertain":
            uncertain_events += 1

    return {
        "total_writes": total_writes,
        "confirmed_writes": confirmed_writes,
        "confirmation_rate_pct": _pct(confirmed_writes, total_writes),
        "retried_recovered": retried_recovered,
        "lost_response_reconciled": lost_response_reconciled,
        "existing_timeline_reconciled": existing_timeline_reconciled,
        "uncertain_pending": uncertain_pending,
        "uncertain_events_total": uncertain_events,
        "webhook_receipts": webhook_receipts,
        "pincode_checks": pincode_checks,
        "pincode_unserviceable": pincode_unserviceable,
        "pincode_unavailable": pincode_unavailable,
        "voice_calls_requested": voice_calls_requested,
        "brand_policy_blocks": brand_policy_blocks,
    }


def _build_insights(summary: dict[str, Any]) -> list[dict[str, str]]:
    insights: list[dict[str, str]] = []
    roi = summary["roi"]
    sla = summary["sla_aging_open"]
    tms = summary["tms_health"]

    if summary["total_ndrs"] == 0:
        return [{"severity": "info", "title": "No NDR data yet", "detail": "Sync from the TMS or open a pilot conversation to populate analytics."}]

    if roi["rescued"] > 0:
        insights.append({
            "severity": "positive",
            "title": f"Estimated freight saved: ₹{roi['estimated_rto_savings_inr']:,.0f}",
            "detail": (
                f"{roi['rescued']} shipments rescued at ~₹{RTO_FREIGHT_MID_INR:.0f} avoided RTO freight "
                f"vs ₹{roi['estimated_cost_inr']:,.2f} estimated messaging cost ({roi['roi_multiple']}x ROI)."
            ),
        })

    if roi["cost_per_rescue_inr"] is not None and roi["cost_per_rescue_inr"] > 10:
        insights.append({
            "severity": "warning",
            "title": "Cost per rescue exceeds Finance ceiling (₹10)",
            "detail": f"Current estimate is ₹{roi['cost_per_rescue_inr']:.2f}/rescue. Reduce multi-turn redirects or reminders.",
        })

    reason_rows = [r for r in summary["by_reason"] if r["total"] >= 3]
    if reason_rows:
        worst_reason = min(reason_rows, key=lambda r: r["rescue_rate_pct"])
        if worst_reason["rescue_rate_pct"] < 50:
            insights.append({
                "severity": "warning",
                "title": f"Lowest rescue rate: {worst_reason['key']} ({worst_reason['rescue_rate_pct']}%)",
                "detail": f"{worst_reason['total']} NDRs in this category; consider targeted opening copy or faster voice escalation.",
            })

    lang_rows = [r for r in summary["by_language"] if r["total"] >= 3]
    if len(lang_rows) >= 2:
        best_lang = max(lang_rows, key=lambda r: r["rescue_rate_pct"])
        worst_lang = min(lang_rows, key=lambda r: r["rescue_rate_pct"])
        gap = best_lang["rescue_rate_pct"] - worst_lang["rescue_rate_pct"]
        if gap >= 15:
            insights.append({
                "severity": "info",
                "title": f"Language performance gap: {worst_lang['key'].upper()} lags {best_lang['key'].upper()} by {gap:.1f} pts",
                "detail": (
                    f"{best_lang['key'].upper()} rescues {best_lang['rescue_rate_pct']}% vs "
                    f"{worst_lang['key'].upper()} at {worst_lang['rescue_rate_pct']}%."
                ),
            })

    aging_over_2h = sla["2h_to_6h"] + sla["over_6h"]
    if aging_over_2h > 0:
        insights.append({
            "severity": "warning",
            "title": f"{aging_over_2h} open NDRs past the 2-hour resolve target",
            "detail": f"{sla['2h_to_6h']} aged 2–6h and {sla['over_6h']} aged >6h. Prioritize voice-call follow-up or human takeover.",
        })

    if tms["uncertain_pending"] > 0:
        insights.append({
            "severity": "warning",
            "title": f"{tms['uncertain_pending']} uncertain TMS writes need ops review",
            "detail": "Filter by 'Handed to ops' and use 'Retry TMS write' (reuses the same idempotency key).",
        })

    if tms["lost_response_reconciled"] > 0 or tms["retried_recovered"] > 0:
        insights.append({
            "severity": "positive",
            "title": "Idempotency & recovery actively prevented duplicates",
            "detail": (
                f"{tms['lost_response_reconciled']} lost-response write(s) reconciled and "
                f"{tms['retried_recovered']} retry write(s) recovered cleanly."
            ),
        })

    if not insights:
        insights.append({
            "severity": "positive",
            "title": "Operations running within pilot targets",
            "detail": "No SLA breaches, uncertain writes, or language gaps detected in the current window.",
        })
    return insights


def _bucket_rows(buckets: dict[str, dict[str, Any]], *, limit: int | None = None) -> list[dict[str, Any]]:
    rows = []
    for key, stats in buckets.items():
        total = stats["total"]
        rows.append({
            "key": key,
            "total": total,
            "contacted": stats["contacted"],
            "replied": stats["replied"],
            "rescued": stats["rescued"],
            "rto_confirmed": stats["rto_confirmed"],
            "opt_outs": stats["opt_outs"],
            "handed_to_ops": stats["handed_to_ops"],
            "rescue_rate_pct": _pct(stats["rescued"], total),
            "rto_rate_pct": _pct(stats["rto_confirmed"], total),
            "avg_messages": round(stats["messages_sum"] / total, 1) if total else 0.0,
            "median_ttr_minutes": _median_minutes(stats["ttr_samples"]),
        })
    rows.sort(key=lambda item: (-item["total"], item["key"]))
    return rows[:limit] if limit else rows


def build_analytics(db: Session) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    conversations = db.scalars(
        select(Conversation).options(joinedload(Conversation.ndr), joinedload(Conversation.messages))
    ).unique().all()

    total = len(conversations)
    contacted = replied = confirmed = tms_verified = rescued = rto_confirmed = opt_outs = 0
    outbound_msgs = customer_msgs = 0

    sla = {"under_30m": 0, "30m_to_2h": 0, "2h_to_6h": 0, "over_6h": 0}
    by_reason: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"total": 0, "contacted": 0, "replied": 0, "rescued": 0, "rto_confirmed": 0,
                 "opt_outs": 0, "handed_to_ops": 0, "messages_sum": 0, "ttr_samples": []}
    )
    by_language: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"total": 0, "contacted": 0, "replied": 0, "rescued": 0, "rto_confirmed": 0,
                 "opt_outs": 0, "handed_to_ops": 0, "messages_sum": 0, "ttr_samples": []}
    )
    by_brand: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"total": 0, "contacted": 0, "replied": 0, "rescued": 0, "rto_confirmed": 0,
                 "opt_outs": 0, "handed_to_ops": 0, "messages_sum": 0, "ttr_samples": []}
    )
    outcomes: dict[str, int] = defaultdict(int)
    ttr_all: list[float] = []

    confirmed_conv_ids = set(
        db.scalars(select(func.distinct(TmsWrite.conversation_id)).where(TmsWrite.status == "confirmed")).all()
    )

    for conv in conversations:
        msgs = conv.messages or []
        has_assistant = any(m.sender == "assistant" for m in msgs)
        has_customer = any(m.sender == "customer" for m in msgs)
        out_count = sum(1 for m in msgs if m.sender == "assistant")
        cust_count = sum(1 for m in msgs if m.sender == "customer")
        outbound_msgs += out_count
        customer_msgs += cust_count

        is_rescued = conv.outcome in {"reattempt", "address_update", "prepaid"}
        is_rto = conv.outcome == "rto"
        is_opt_out = bool(conv.opted_out or conv.state == "opted_out")
        is_confirmed = conv.state in {"resolved", "opted_out"} or conv.id in confirmed_conv_ids
        is_verified = conv.id in confirmed_conv_ids

        if has_assistant:
            contacted += 1
        if has_customer:
            replied += 1
        if is_confirmed:
            confirmed += 1
        if is_verified:
            tms_verified += 1
        if is_rescued:
            rescued += 1
        if is_rto:
            rto_confirmed += 1
        if is_opt_out:
            opt_outs += 1

        if conv.outcome:
            outcomes[conv.outcome] += 1
        elif conv.state == "closed_refused":
            outcomes["closed_refused"] += 1
        elif conv.state == "handed_to_ops":
            outcomes["handed_to_ops"] += 1
        else:
            outcomes["in_progress"] += 1

        created = _norm_dt(conv.created_at)
        updated = _norm_dt(conv.updated_at)
        ttr: float | None = None
        if conv.state == "resolved" and created and updated:
            ttr = max(0.0, (updated - created).total_seconds() / 60.0)
            ttr_all.append(ttr)

        if conv.state not in {"resolved", "opted_out", "closed_refused"} and created:
            age_min = max(0.0, (now - created).total_seconds() / 60.0)
            if age_min < 30:
                sla["under_30m"] += 1
            elif age_min < 120:
                sla["30m_to_2h"] += 1
            elif age_min < 360:
                sla["2h_to_6h"] += 1
            else:
                sla["over_6h"] += 1

        reason_key = conv.ndr.reason_code if conv.ndr else "UNKNOWN"
        lang_key = conv.language or "en"
        brand_key = str((conv.ndr.payload or {}).get("brand") or "Unknown") if conv.ndr else "Unknown"
        for bucket in (by_reason[reason_key], by_language[lang_key], by_brand[brand_key]):
            bucket["total"] += 1
            bucket["contacted"] += int(has_assistant)
            bucket["replied"] += int(has_customer)
            bucket["rescued"] += int(is_rescued)
            bucket["rto_confirmed"] += int(is_rto)
            bucket["opt_outs"] += int(is_opt_out)
            bucket["handed_to_ops"] += int(conv.state == "handed_to_ops")
            bucket["messages_sum"] += len(msgs)
            if ttr is not None:
                bucket["ttr_samples"].append(ttr)

    tms_health = build_tms_health(db)
    llm_calls_est = customer_msgs if (LLM_ENABLED and llm._active_api_key()) else 0
    estimated_cost = round(outbound_msgs * COST_PER_MESSAGE_INR + llm_calls_est * COST_PER_LLM_CALL_INR, 2)
    savings_low = round(rescued * RTO_FREIGHT_LOW_INR, 2)
    savings_mid = round(rescued * RTO_FREIGHT_MID_INR, 2)
    savings_high = round(rescued * RTO_FREIGHT_HIGH_INR, 2)
    net_savings = round(savings_mid - estimated_cost, 2)
    roi_multiple = round(savings_mid / estimated_cost, 1) if estimated_cost > 0 else 0.0
    cost_per_rescue = round(estimated_cost / rescued, 2) if rescued else None

    result: dict[str, Any] = {
        "generated_at": now.isoformat(),
        "pii_included": False,
        "total_ndrs": total,
        "rescue_rate_pct": _pct(rescued, total),
        "rto_rate_pct": _pct(rto_confirmed, total),
        "opt_out_rate_pct": _pct(opt_outs, total),
        "reply_rate_pct": _pct(replied, contacted),
        "median_ttr_minutes": _median_minutes(ttr_all),
        "funnel": [
            {"stage": "Ingested", "count": total, "pct": 100.0 if total else 0.0},
            {"stage": "Contacted", "count": contacted, "pct": _pct(contacted, total)},
            {"stage": "Replied", "count": replied, "pct": _pct(replied, total)},
            {"stage": "Confirmed", "count": confirmed, "pct": _pct(confirmed, total)},
            {"stage": "TMS Verified", "count": tms_verified, "pct": _pct(tms_verified, total)},
            {"stage": "Rescued", "count": rescued, "pct": _pct(rescued, total)},
        ],
        "outcomes": dict(outcomes),
        "roi": {
            "rescued": rescued,
            "rto_confirmed": rto_confirmed,
            "estimated_cost_inr": estimated_cost,
            "cost_per_rescue_inr": cost_per_rescue,
            "rto_freight_assumption_inr": RTO_FREIGHT_MID_INR,
            "estimated_rto_savings_low_inr": savings_low,
            "estimated_rto_savings_inr": savings_mid,
            "estimated_rto_savings_high_inr": savings_high,
            "net_savings_inr": net_savings,
            "roi_multiple": roi_multiple,
            "outbound_messages": outbound_msgs,
            "customer_messages": customer_msgs,
        },
        "sla_aging_open": sla,
        "by_reason": _bucket_rows(by_reason),
        "by_language": _bucket_rows(by_language),
        "by_brand": _bucket_rows(by_brand, limit=12),
        "tms_health": tms_health,
    }
    result["insights"] = _build_insights(result)
    return result


def generate_executive_brief(analytics: dict[str, Any]) -> dict[str, Any]:
    """Generate an executive summary strictly from anonymized aggregate metrics (zero PII)."""
    # Explicit allowlist ensures zero customer/PII fields can ever be serialized.
    aggregate_payload = {
        "total_ndrs": analytics["total_ndrs"],
        "rescue_rate_pct": analytics["rescue_rate_pct"],
        "rto_rate_pct": analytics["rto_rate_pct"],
        "reply_rate_pct": analytics["reply_rate_pct"],
        "opt_out_rate_pct": analytics["opt_out_rate_pct"],
        "median_ttr_minutes": analytics["median_ttr_minutes"],
        "roi": analytics["roi"],
        "sla_aging_open": analytics["sla_aging_open"],
        "by_reason": analytics["by_reason"],
        "by_language": analytics["by_language"],
        "tms_health": analytics["tms_health"],
    }

    if LLM_ENABLED and llm._active_api_key() and llm.LLM_PROVIDER == "anthropic":
        try:
            response = httpx.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": llm._active_api_key(),
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": "claude-haiku-4-5-20251001",
                    "max_tokens": 260,
                    "system": (
                        "You are an operations analyst for a D2C last-mile delivery NDR rescue desk. "
                        "Write a concise 4-bullet executive brief from the provided AGGREGATED stats only: "
                        "(1) Rescue & RTO ROI, (2) biggest bottleneck by reason/language, "
                        "(3) TMS reliability & SLA risk, (4) one concrete action for next week. "
                        "Never invent numbers not present in the JSON."
                    ),
                    "messages": [{"role": "user", "content": str(aggregate_payload)}],
                },
                timeout=8.0,
            )
            response.raise_for_status()
            blocks = response.json().get("content") or []
            text = " ".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
            if text:
                return {"mode": "llm", "pii_sent": False, "brief": text, "insights": analytics["insights"]}
        except Exception:
            pass

    roi = analytics["roi"]
    lines = [
        f"• Rescue & ROI: {roi['rescued']} of {analytics['total_ndrs']} NDRs rescued "
        f"({analytics['rescue_rate_pct']}%) with {roi['rto_confirmed']} confirmed RTOs "
        f"({analytics['rto_rate_pct']}%). Estimated RTO freight saved: ₹{roi['estimated_rto_savings_inr']:,.0f} "
        f"(range ₹{roi['estimated_rto_savings_low_inr']:,.0f}–₹{roi['estimated_rto_savings_high_inr']:,.0f}) "
        f"vs ₹{roi['estimated_cost_inr']:,.2f} messaging cost ({roi['roi_multiple']}x ROI).",
    ]
    if analytics["by_reason"]:
        worst = min(analytics["by_reason"], key=lambda r: r["rescue_rate_pct"])
        best = max(analytics["by_reason"], key=lambda r: r["rescue_rate_pct"])
        lines.append(
            f"• Reason spread: Strongest is {best['key']} ({best['rescue_rate_pct']}% rescue); "
            f"weakest is {worst['key']} ({worst['rescue_rate_pct']}% rescue across {worst['total']} NDRs)."
        )
    tms = analytics["tms_health"]
    sla = analytics["sla_aging_open"]
    lines.append(
        f"• TMS & SLA: {tms['confirmed_writes']}/{tms['total_writes']} writes confirmed "
        f"({tms['lost_response_reconciled']} lost-response reconciled, {tms['retried_recovered']} retry recovered, "
        f"{tms['uncertain_pending']} uncertain pending). Open aging >2h: {sla['2h_to_6h'] + sla['over_6h']}."
    )
    lines.append(
        "• Next action: Trigger outbound voice-call escalation for open NDRs aged >2h and review any "
        "language/reason bucket below 50% rescue rate."
    )
    return {"mode": "deterministic", "pii_sent": False, "brief": "\n".join(lines), "insights": analytics["insights"]}
