import asyncio
import uuid

from fastapi.testclient import TestClient

from app import main
from app.main import app
from app.tms import TmsClient, TmsError


def test_eval_hooks_remain_enabled_in_production_when_configured(monkeypatch):
    conversation_id = f"test-production-eval-{uuid.uuid4().hex}"

    async def no_poll():
        await asyncio.Event().wait()

    monkeypatch.setattr(main, "APP_ENV", "production")
    monkeypatch.setattr(main, "EVAL_ENABLED", True)
    monkeypatch.setattr(main, "background_polling", no_poll)

    with TestClient(app) as client:
        response = client.post("/api/eval/conversations", json={
            "conversation_id": conversation_id,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
        })

    assert response.status_code == 200
    assert response.json()["id"] == conversation_id


def test_confirmed_reattempt_is_written_once_and_stop_blocks_followups(monkeypatch):
    from datetime import date
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 23))
    reattempt_id = f"test-reattempt-{uuid.uuid4().hex}"
    optout_id = f"test-stop-{uuid.uuid4().hex}"
    with TestClient(app) as client:
        create = client.post("/api/eval/conversations", json={
            "conversation_id": reattempt_id,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
        })
        assert create.status_code == 200

        proposed = client.post(f"/api/eval/conversations/{reattempt_id}/messages",
                               json={"text": "Deliver tomorrow in the evening"})
        assert proposed.status_code == 200
        assert proposed.json()["state"] == "confirming"
        assert proposed.json()["conversation"]["messages"][-2]["sender"] == "customer"

        confirmed = client.post(f"/api/eval/conversations/{reattempt_id}/messages",
                                json={"text": "Yes, correct"})
        assert confirmed.status_code == 200
        assert confirmed.json()["state"] == "resolved"
        assert confirmed.json()["outcome"] == "reattempt"

        detail = client.get(f"/api/ops/conversations/{reattempt_id}")
        assert detail.status_code == 200
        assert sum(message["sender"] == "assistant" and "scheduled" in message["text"]
                   for message in detail.json()["messages"]) == 1
        timeline = client.get(f"/api/ops/conversations/{reattempt_id}/timeline")
        assert timeline.status_code == 200
        assert sum(event["event_type"] == "reattempt" for event in timeline.json()) == 1
        duplicate_yes = client.post(f"/api/eval/conversations/{reattempt_id}/messages",
                                    json={"text": "Yes, correct"}).json()
        assert duplicate_yes["reply"] is None
        assert duplicate_yes["outcome"] == "reattempt"

        stop = client.post("/api/eval/conversations", json={
            "conversation_id": optout_id,
            "reason_code": "ADDRESS_ISSUE",
            "language": "en",
        })
        assert stop.status_code == 200
        opted_out = client.post(f"/api/eval/conversations/{optout_id}/messages",
                                json={"text": "STOP"})
        assert opted_out.json()["state"] == "opted_out"
        followup = client.post(f"/api/eval/conversations/{optout_id}/messages",
                               json={"text": "Please try tomorrow"})
        assert followup.json()["reply"] is None


def test_uncertain_write_is_queued_and_retried_with_same_idempotency_key(monkeypatch):
    from datetime import date
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 23))
    conversation_id = f"test-retry-{uuid.uuid4().hex}"
    keys = []

    def flaky_write(self, awb, action, payload, idempotency_key):
        keys.append(idempotency_key)
        if len(keys) == 1:
            raise TmsError("simulated transient failure")
        return {"ok": True}

    monkeypatch.setattr(TmsClient, "write", flaky_write)
    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conversation_id,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
        })
        client.post(f"/api/eval/conversations/{conversation_id}/messages",
                    json={"text": "Deliver tomorrow in the evening"})
        failed = client.post(f"/api/eval/conversations/{conversation_id}/messages",
                             json={"text": "Yes, correct"}).json()
        assert failed["state"] == "handed_to_ops"
        assert failed["conversation"]["pending_action"]["action"] == "reattempt"

        retried = client.post(f"/api/ops/conversations/{conversation_id}/retry-write")
        assert retried.status_code == 200
        assert retried.json()["state"] == "resolved"
        assert len(keys) == 2 and keys[0] == keys[1]


def test_stop_overrides_human_takeover():
    conversation_id = f"test-stop-human-{uuid.uuid4().hex}"
    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conversation_id,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
        })
        client.post(f"/api/ops/conversations/{conversation_id}/takeover")
        stopped = client.post(f"/api/eval/conversations/{conversation_id}/messages",
                              json={"text": "STOP"})
        assert stopped.json()["state"] == "opted_out"
        assert stopped.json()["reply"]


def test_five_digit_pincode_is_rejected_then_corrected_without_reentering_address():
    conversation_id = f"test-address-{uuid.uuid4().hex}"
    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conversation_id,
            "reason_code": "ADDRESS_ISSUE",
            "language": "en",
            "city": "Mumbai",
        })
        rejected = client.post(f"/api/eval/conversations/{conversation_id}/messages", json={
            "text": "Flat 302, Shanti Apartments, SBI ATM ke paas, pincode 56003"
        }).json()
        assert rejected["state"] == "collecting"
        assert "6-digit" in rejected["reply"]

        corrected = client.post(f"/api/eval/conversations/{conversation_id}/messages", json={
            "text": "Sorry, correct pincode 560038"
        }).json()
        assert corrected["state"] == "confirming", corrected
        assert corrected["conversation"]["pending_action"]["landmark"] == "SBI ATM"

        confirmed = client.post(f"/api/eval/conversations/{conversation_id}/messages",
                                json={"text": "Yes, correct"}).json()
        assert confirmed["state"] == "resolved"
        assert confirmed["outcome"] == "address_update"
