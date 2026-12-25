import uuid
from datetime import date

from fastapi.testclient import TestClient

from app import agent, main
from app.main import app


def test_zero_llm_nlu_greetings_language_switch_negation_and_synonyms(monkeypatch):
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 23))
    ta_id = f"test-greet-ta-{uuid.uuid4().hex}"
    neg_id = f"test-neg-sched-{uuid.uuid4().hex}"
    syn_id = f"test-syn-prepaid-{uuid.uuid4().hex}"
    away_id = f"test-away-{uuid.uuid4().hex}"

    with TestClient(app) as client:
        # Greeting keeps Tamil language stable and does not increment redirect_count.
        client.post("/api/eval/conversations", json={
            "conversation_id": ta_id, "reason_code": "CUSTOMER_NOT_REACHABLE", "language": "ta",
        })
        hi_res = client.post(f"/api/eval/conversations/{ta_id}/messages", json={"text": "hi"}).json()
        assert hi_res["conversation"]["language"] == "ta"
        assert hi_res["conversation"]["redirect_count"] == 0
        assert "வணக்கம்" in hi_res["reply"]

        # Explicit switch flips cleanly to English without redirecting.
        sw_res = client.post(f"/api/eval/conversations/{ta_id}/messages", json={"text": "English please"}).json()
        assert sw_res["conversation"]["language"] == "en"
        assert sw_res["conversation"]["redirect_count"] == 0

        # Negation-aware day & slot parsing: "not morning, evening" + "kal nahi, parso"
        client.post("/api/eval/conversations", json={
            "conversation_id": neg_id, "reason_code": "CUSTOMER_NOT_REACHABLE", "language": "hinglish",
        })
        neg = client.post(
            f"/api/eval/conversations/{neg_id}/messages",
            json={"text": "kal nahi, parso, not morning evening please"},
        ).json()
        assert neg["state"] == "confirming"
        assert neg["conversation"]["pending_action"]["day_offset"] == 2
        assert neg["conversation"]["pending_action"]["slot"] == "evening"

        # Indirect Hinglish synonym for prepaid switch.
        client.post("/api/eval/conversations", json={
            "conversation_id": syn_id, "reason_code": "COD_NOT_READY", "language": "hinglish",
        })
        syn = client.post(f"/api/eval/conversations/{syn_id}/messages", json={"text": "cash nahi hai, gpay link bhej do"}).json()
        assert syn["state"] == "confirming"
        assert syn["conversation"]["pending_action"]["action"] == "prepaid"

        # Out-of-station / unavailable note gets helpful reply, not off-topic redirect.
        client.post("/api/eval/conversations", json={
            "conversation_id": away_id, "reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en",
        })
        away = client.post(f"/api/eval/conversations/{away_id}/messages", json={"text": "I am out of station"}).json()
        assert away["state"] == "collecting"
        assert away["conversation"]["redirect_count"] == 0
        assert "available" in away["reply"].lower()


def test_analytics_tms_health_audit_brief_and_csv_export(monkeypatch):
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 23))
    conv_id = f"test-analytics-{uuid.uuid4().hex}"
    awb = f"AWB-ANL-{uuid.uuid4().hex[:6]}"
    brand = f"AnalyticsBrand-{uuid.uuid4().hex[:5]}"

    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conv_id,
            "awb": awb,
            "brand": brand,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
            "customer_phone": "9876543210",
        })
        client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": "tomorrow evening"})
        client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": "yes"})

        anl = client.get("/api/ops/analytics")
        assert anl.status_code == 200
        data = anl.json()
        assert data["pii_included"] is False
        assert data["roi"]["estimated_rto_savings_inr"] >= 175
        assert len(data["funnel"]) == 6
        assert data["tms_health"]["confirmed_writes"] >= 1
        assert data["insights"]

        health = client.get("/api/ops/tms-health")
        assert health.status_code == 200
        assert health.json()["confirmed_writes"] >= 1

        # Executive brief works deterministically with zero PII sent.
        brief = client.post("/api/ops/analytics/ai-brief")
        assert brief.status_code == 200
        assert brief.json()["pii_sent"] is False
        assert brief.json()["mode"] in {"deterministic", "llm"}
        assert "9876543210" not in brief.json()["brief"]

        # Audit card exposes write idempotency key & last customer message.
        audit = client.get(f"/api/ops/conversations/{conv_id}/audit")
        assert audit.status_code == 200
        assert audit.json()["awb"] == awb
        assert audit.json()["outcome"] == "reattempt"
        assert audit.json()["writes"]
        assert audit.json()["writes"][0]["idempotency_key"].startswith("ndr-")

        # Distinct brands list includes our brand.
        brands_res = client.get("/api/ops/brands-list")
        assert brands_res.status_code == 200
        assert brand in brands_res.json()["brands"]

        # CSV export masks phone numbers (never leaks raw phone).
        exported = client.get(f"/api/ops/export.csv?status=all&brand={brand}")
        assert exported.status_code == 200
        assert "text/csv" in exported.headers["content-type"]
        assert awb in exported.text
        assert "9876543210" not in exported.text
        assert "******3210" in exported.text
