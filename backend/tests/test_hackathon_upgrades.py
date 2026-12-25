import asyncio
import uuid
from datetime import date

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import agent, llm, main
from app.db import SessionLocal
from app.main import app
from app.models import Conversation, TimelineEvent, TmsWrite
from app.tms import TmsClient, TmsError, shipment_matches_action


def test_eval_hook_exact_judge_contract_and_transient_key_retention(monkeypatch):
    awb = f"AWB-JUDGE-{uuid.uuid4().hex[:8]}"
    captured_keys: list[str | None] = []
    written_payloads: list[tuple[str, str, dict]] = []

    def fake_get_ndr(self, target_awb):
        captured_keys.append(self.api_key)
        assert target_awb == awb
        return {
            "data": [{
                "ndr_id": f"NDR-{awb}",
                "awb": awb,
                "brand": "JudgeBrand",
                "reason_code": "COD_NOT_READY",
                "customer": {"name": "Asha", "phone": "9876543210", "preferred_language": "en"},
                "address": {"city": "Bengaluru", "pincode": "560001"},
                "payment_mode": "COD",
                "cod_amount": 799,
            }],
            "page": 1,
            "per_page": 1,
            "total": 1,
            "next_page": None,
        }

    def fake_get_shipment(self, target_awb):
        captured_keys.append(self.api_key)
        return {"awb": target_awb, "status": "NDR", "payment_mode": "COD", "timeline": []}

    def fake_write(self, target_awb, action, payload, idempotency_key):
        captured_keys.append(self.api_key)
        written_payloads.append((target_awb, action, payload))
        return {"ok": True}

    monkeypatch.setattr("app.tms.TMS_BASE_URL", "https://tms.invalid")
    monkeypatch.setattr(TmsClient, "get_ndr_by_awb", fake_get_ndr)
    monkeypatch.setattr(TmsClient, "get_shipment", fake_get_shipment)
    monkeypatch.setattr(TmsClient, "write", fake_write)

    with TestClient(app) as client:
        created = client.post("/api/eval/conversations", json={"awb": awb, "tms_api_key": "judge-secret-key"})
        assert created.status_code == 200
        data = created.json()
        assert data["conversation_id"] == data["id"]
        assert isinstance(data["messages"], list) and len(data["messages"]) == 1
        assert "text" in data["messages"][0]

        # Re-posting the same AWB must not 500 with IntegrityError.
        duplicate = client.post("/api/eval/conversations", json={"awb": awb, "tms_api_key": "judge-secret-key"})
        assert duplicate.status_code == 200
        assert duplicate.json()["conversation_id"] == data["conversation_id"]

        conv_id = data["conversation_id"]
        step1 = client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": "switch to prepaid"})
        assert step1.status_code == 200
        assert step1.json()["messages"] and isinstance(step1.json()["messages"][0]["text"], str)

        step2 = client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": "yes"})
        assert step2.status_code == 200
        assert step2.json()["state"] == "resolved"
        assert step2.json()["outcome"] == "prepaid"
        assert step2.json()["messages"] and "prepaid" in step2.json()["messages"][0]["text"].lower()

    assert written_payloads == [(awb, "prepaid", {"mode": "prepaid"})]
    assert all(key == "judge-secret-key" for key in captured_keys)


def test_lost_response_reconciliation_against_real_sandbox_fields(monkeypatch):
    conversation_id = f"test-lost-resp-{uuid.uuid4().hex}"
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 23))
    get_calls = {"count": 0}
    expected_date = "2026-12-24"

    def fake_get_shipment(self, awb):
        get_calls["count"] += 1
        if get_calls["count"] == 1:
            return {"awb": awb, "status": "NDR", "next_attempt": None, "timeline": []}
        return {
            "awb": awb,
            "status": "REATTEMPT_SCHEDULED",
            "next_attempt": {"date": expected_date, "slot": "evening"},
            "timeline": [{"event": "REATTEMPT_SCHEDULED", "detail": f"{expected_date} evening"}],
        }

    def fake_write_lost(self, awb, action, payload, idempotency_key):
        raise TmsError("Connection reset after write succeeded")

    monkeypatch.setattr("app.tms.TMS_BASE_URL", "https://tms.invalid")
    monkeypatch.setattr(TmsClient, "get_shipment", fake_get_shipment)
    monkeypatch.setattr(TmsClient, "write", fake_write_lost)

    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conversation_id,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
        })
        client.post(f"/api/eval/conversations/{conversation_id}/messages", json={"text": "tomorrow evening"})
        res = client.post(f"/api/eval/conversations/{conversation_id}/messages", json={"text": "yes"})
        assert res.status_code == 200
        assert res.json()["state"] == "resolved"
        assert res.json()["outcome"] == "reattempt"
        tl = client.get(f"/api/ops/conversations/{conversation_id}/timeline").json()
        assert tl[-1]["event_type"] == "reattempt"
        assert tl[-1]["payload"]["source"] == "lost_response_reconciled"


def test_immediate_pincode_check_and_outage_safety(monkeypatch):
    bad_id = f"test-bad-pin-{uuid.uuid4().hex}"
    outage_id = f"test-outage-pin-{uuid.uuid4().hex}"
    monkeypatch.setattr(TmsClient, "get_pincode", lambda self, pin: {"pincode": pin, "valid": True, "serviceable": False})

    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": bad_id, "reason_code": "ADDRESS_ISSUE", "language": "en",
        })
        res = client.post(
            f"/api/eval/conversations/{bad_id}/messages",
            json={"text": "Flat 12B, MG Road, near Metro Station, 999999"},
        ).json()
        assert res["state"] == "collecting"
        assert "can’t deliver" in res["reply"].lower() or "can't deliver" in res["reply"].lower()

        def raise_outage(self, pin):
            raise TmsError("TMS 503")

        monkeypatch.setattr(TmsClient, "get_pincode", raise_outage)
        client.post("/api/eval/conversations", json={
            "conversation_id": outage_id, "reason_code": "ADDRESS_ISSUE", "language": "en",
        })
        outage_res = client.post(
            f"/api/eval/conversations/{outage_id}/messages",
            json={"text": "Flat 12B, MG Road, near Metro Station, 560001"},
        ).json()
        assert outage_res["state"] == "handed_to_ops"
        assert "couldn’t verify" in outage_res["reply"].lower() or "couldn't verify" in outage_res["reply"].lower()


def test_hindi_tamil_off_topic_and_sunday_followup(monkeypatch):
    hi_id = f"test-hi-off-{uuid.uuid4().hex}"
    ta_id = f"test-ta-off-{uuid.uuid4().hex}"
    sun_id = f"test-sun-yes-{uuid.uuid4().hex}"

    # Friday 2026-12-25 -> day_offset 2 ("परसों") is Sunday 2026-12-27.
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 25))
    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": hi_id, "reason_code": "CUSTOMER_NOT_REACHABLE", "language": "hi",
        })
        hi_res = client.post(f"/api/eval/conversations/{hi_id}/messages", json={"text": "आज मैच कौन जीता?"}).json()
        assert hi_res["state"] == "collecting"
        assert hi_res["conversation"]["pending_action"] is None
        assert hi_res["conversation"]["redirect_count"] == 1

        client.post("/api/eval/conversations", json={
            "conversation_id": ta_id, "reason_code": "CUSTOMER_NOT_REACHABLE", "language": "ta",
        })
        ta_res = client.post(f"/api/eval/conversations/{ta_id}/messages", json={"text": "இன்று மேட்ச் யார் ஜெயித்தார்?"}).json()
        assert ta_res["state"] == "collecting"
        assert ta_res["conversation"]["pending_action"] is None
        assert ta_res["conversation"]["redirect_count"] == 1

        client.post("/api/eval/conversations", json={
            "conversation_id": sun_id, "reason_code": "CUSTOMER_NOT_REACHABLE", "language": "hi",
        })
        rejected = client.post(f"/api/eval/conversations/{sun_id}/messages", json={"text": "परसों सुबह"}).json()
        assert rejected["state"] == "collecting"
        assert rejected["conversation"]["pending_action"] is None
        followup = client.post(f"/api/eval/conversations/{sun_id}/messages", json={"text": "हाँ, सही है"}).json()
        assert followup["conversation"]["redirect_count"] == 0
        assert followup["state"] == "collecting"


def test_brand_config_crud_and_enforcement_plus_voice_call_and_metrics():
    brand_name = f"NoRto-{uuid.uuid4().hex[:6]}"
    conv_id = f"test-brand-{uuid.uuid4().hex}"
    opt_id = f"test-voice-opt-{uuid.uuid4().hex}"
    with TestClient(app) as client:
        saved = client.put(f"/api/brands/{brand_name}", json={
            "tone": "warm and brief",
            "allowed_actions": ["reattempt", "address_update"],
            "languages": ["en", "hinglish"],
        })
        assert saved.status_code == 200
        brands = client.get("/api/brands").json()
        assert any(b["brand"] == brand_name for b in brands)

        client.post("/api/eval/conversations", json={
            "conversation_id": conv_id,
            "reason_code": "COD_NOT_READY",
            "brand": brand_name,
            "language": "en",
        })
        blocked = client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": "prepaid"}).json()
        assert blocked["state"] == "collecting"
        assert blocked["conversation"]["pending_action"] is None
        assert "not available" in blocked["reply"].lower() or "isn’t available" in blocked["reply"].lower()
        tl = client.get(f"/api/ops/conversations/{conv_id}/timeline").json()
        assert any(event["event_type"] == "brand_policy_blocked" for event in tl)

        # Voice call succeeds on active conversation and logs timeline event.
        vc = client.post(f"/api/ops/conversations/{conv_id}/voice-call")
        assert vc.status_code == 200
        assert vc.json()["queued"] is True
        tl2 = client.get(f"/api/ops/conversations/{conv_id}/timeline").json()
        assert any(event["event_type"] == "voice_call_requested" for event in tl2)

        # Opt-out is still always allowed even when restricted by brand config.
        opt = client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": "STOP"}).json()
        assert opt["state"] == "opted_out"
        assert client.post(f"/api/ops/conversations/{conv_id}/voice-call").status_code == 409

        # Metrics include new funnel, TTR, and estimated cost fields.
        metrics = client.get("/api/ops/metrics").json()
        for key in (
            "contacted", "contacted_rate", "rto_confirmed", "handed_to_ops",
            "human_takeover", "closed_refused", "median_time_to_resolve_minutes",
            "estimated_cost_inr", "cost_per_rescue_inr", "cost_model",
        ):
            assert key in metrics

        deleted = client.delete(f"/api/brands/{brand_name}")
        assert deleted.status_code == 200


def test_llm_output_drops_forbidden_promise(monkeypatch):
    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"content": [{
                "type": "tool_use",
                "input": {
                    "intent": "question",
                    "reply": "Sure, I will give you a 20% refund right away.",
                },
            }]}

    monkeypatch.setattr(llm, "LLM_ENABLED", True)
    monkeypatch.setattr(llm, "ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(llm.httpx, "post", lambda url, **kwargs: FakeResponse())
    result = llm.understand("Can I get something?", "CUSTOMER_NOT_REACHABLE", None, [], [])
    assert result is not None
    assert "reply" not in result


def test_poll_tms_handles_meta_and_has_more_pagination(monkeypatch):
    pages = {
        1: {
            "data": [{
                "ndr_id": f"pg1-{uuid.uuid4().hex}",
                "awb": f"awb1-{uuid.uuid4().hex}",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "customer": {"name": "One"},
                "address": {"city": "Delhi"},
            }],
            "meta": {"next_page": 2},
        },
        2: {
            "data": [{
                "ndr_id": f"pg2-{uuid.uuid4().hex}",
                "awb": f"awb2-{uuid.uuid4().hex}",
                "reason_code": "COD_NOT_READY",
                "customer": {"name": "Two"},
                "address": {"city": "Mumbai"},
            }],
            "has_more": True,
        },
        3: {"data": [], "has_more": False},
    }

    async def no_poll():
        await asyncio.Event().wait()

    monkeypatch.setattr(TmsClient, "list_ndrs", lambda self, page=1, per_page=50: pages[page])
    monkeypatch.setattr(main, "background_polling", no_poll)
    with TestClient(app):
        assert main.poll_tms(full_sweep=True) == 2


def test_shipment_matches_action_real_sandbox_shapes():
    assert shipment_matches_action(
        {"next_attempt": {"date": "2026-12-24", "slot": "evening"}, "timeline": []},
        "reattempt",
        {"date": "2026-12-24", "slot": "evening"},
        "k1",
    )
    assert shipment_matches_action({"payment_mode": "prepaid", "timeline": []}, "prepaid", {"mode": "prepaid"}, "k2")
    assert shipment_matches_action({"payment_mode": "PREPAID_PENDING", "timeline": []}, "prepaid", {"mode": "prepaid"}, "k2b")
    assert shipment_matches_action(
        {"payment_mode": "COD", "timeline": [{"event": "PAYMENT_LINK_SENT"}]},
        "prepaid",
        {"mode": "prepaid"},
        "k2c",
    )
    assert shipment_matches_action({"opted_out": True, "timeline": []}, "opt_out", {}, "k3")
    assert shipment_matches_action({"status": "RTO_INITIATED", "timeline": []}, "rto", {"reason": "x"}, "k4")
    assert shipment_matches_action(
        {"address": {"line1": "Flat 4", "pincode": "560001"}, "timeline": []},
        "address_update",
        {"line1": "Flat 4", "pincode": "560001"},
        "k5",
    )


def test_out_of_window_and_explicit_dates_give_helpful_guidance(monkeypatch):
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 25))
    conv_id = f"test-far-date-{uuid.uuid4().hex}"
    in_window_id = f"test-month-date-{uuid.uuid4().hex}"
    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conv_id,
            "reason_code": "COD_NOT_READY",
            "language": "en",
        })
        far = client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "can you come on 27/12/2027?"},
        ).json()
        assert far["state"] == "collecting"
        assert far["conversation"]["redirect_count"] == 0
        assert "27 Dec 2027" in far["reply"]
        assert "next 3 days" in far["reply"].lower()
        assert "Sat 26 Dec" in far["reply"]

        week = client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "deliver next week"},
        ).json()
        assert week["state"] == "collecting"
        assert week["conversation"]["redirect_count"] == 0
        assert "next 3 days" in week["reply"].lower()

        client.post("/api/eval/conversations", json={
            "conversation_id": in_window_id,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
        })
        valid_date = client.post(
            f"/api/eval/conversations/{in_window_id}/messages",
            json={"text": "26 Dec evening"},
        ).json()
        assert valid_date["state"] == "confirming"
        assert valid_date["conversation"]["pending_action"]["delivery_date"] == "2026-12-26"
        assert valid_date["conversation"]["pending_action"]["slot"] == "evening"
