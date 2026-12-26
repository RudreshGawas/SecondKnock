import asyncio
import hashlib
import json
import uuid
from datetime import date, datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import main
from app import llm
from app.db import SessionLocal
from app.main import app
from app.models import Conversation, NdrEvent, TmsWrite
from app.tms import TmsClient


def test_partial_schedule_and_confirmation_correction(monkeypatch):
    conversation_id = f"test-partial-{uuid.uuid4().hex}"
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 22))
    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conversation_id,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
        })
        partial = client.post(f"/api/eval/conversations/{conversation_id}/messages",
                              json={"text": "tomorrow"}).json()
        assert partial["state"] == "collecting"
        assert partial["conversation"]["pending_action"]["day_offset"] == 1
        assert partial["conversation"]["pending_action"]["slot"] is None

        completed = client.post(f"/api/eval/conversations/{conversation_id}/messages",
                                json={"text": "evening"}).json()
        assert completed["state"] == "confirming"
        corrected = client.post(f"/api/eval/conversations/{conversation_id}/messages",
                                json={"text": "no, day after tomorrow morning"}).json()
        assert corrected["state"] == "confirming"
        assert corrected["conversation"]["pending_action"]["day_offset"] == 2
        assert corrected["conversation"]["pending_action"]["slot"] == "morning"
        assert "the day after tomorrow" in corrected["reply"]

        confirmed = client.post(f"/api/eval/conversations/{conversation_id}/messages",
                                json={"text": "yes please"}).json()
        assert confirmed["state"] == "resolved"
        assert confirmed["outcome"] == "reattempt"


def test_refused_order_acceptance_keeps_collecting_schedule_details(monkeypatch):
    conversation_id = f"test-refused-{uuid.uuid4().hex}"
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 22))
    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conversation_id,
            "reason_code": "CUSTOMER_REFUSED",
            "language": "en",
        })
        acceptance = client.post(f"/api/eval/conversations/{conversation_id}/messages",
                                 json={"text": "yes I want it"}).json()
        assert acceptance["state"] == "collecting"
        assert acceptance["conversation"]["pending_action"]["action"] == "reattempt"
        schedule = client.post(f"/api/eval/conversations/{conversation_id}/messages",
                               json={"text": "tomorrow evening"}).json()
        assert schedule["state"] == "confirming"
        assert schedule["conversation"]["pending_action"]["slot"] == "evening"
        result = client.post(f"/api/eval/conversations/{conversation_id}/messages",
                             json={"text": "yes please"}).json()
        assert result["state"] == "resolved"
        assert result["outcome"] == "reattempt"


def test_retry_requires_a_persisted_customer_confirmed_write():
    conversation_id = f"test-no-retry-{uuid.uuid4().hex}"
    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conversation_id,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
        })
        client.post(f"/api/eval/conversations/{conversation_id}/messages",
                    json={"text": "tomorrow evening"})
        response = client.post(f"/api/ops/conversations/{conversation_id}/retry-write")
        assert response.status_code == 409


def test_retry_rejects_an_attempt_with_an_invalid_address():
    conversation_id = f"test-invalid-address-retry-{uuid.uuid4().hex}"
    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conversation_id,
            "reason_code": "ADDRESS_ISSUE",
            "language": "en",
        })
        with SessionLocal() as db:
            conversation = db.get(Conversation, conversation_id)
            conversation.state = "handed_to_ops"
            conversation.pending_action = {
                "action": "address_update",
                "line1": "Flat 3",
                "landmark": "City Mall",
                "pincode": "56003",
                "invalid_pincode": "56003",
            }
            db.add(TmsWrite(
                idempotency_key=f"test-invalid-{uuid.uuid4().hex}",
                conversation_id=conversation_id,
                awb=conversation.ndr.awb,
                action="address_update",
                payload={"pincode": "56003"},
                status="uncertain",
            ))
            db.commit()
        response = client.post(f"/api/ops/conversations/{conversation_id}/retry-write")
        assert response.status_code == 409


def test_chat_routes_require_token_and_chat_listing_requires_ops_password(monkeypatch):
    conversation_id = f"test-chat-auth-{uuid.uuid4().hex}"
    monkeypatch.setattr(main, "OPS_PASSWORD", "test-ops-password")
    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conversation_id,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
        })
        assert client.get("/api/chat/conversations").status_code == 401
        assert client.get(f"/api/chat/conversations/{conversation_id}/messages").status_code == 401
        rows = client.get("/api/chat/conversations", headers={
            "X-Ops-Password": "test-ops-password",
        })
        assert rows.status_code == 200
        token = next(row["chat_token"] for row in rows.json() if row["id"] == conversation_id)
        assert client.get(
            f"/api/chat/conversations/{conversation_id}/messages",
            headers={"X-Chat-Token": token},
        ).status_code == 200
        assert client.post(
            f"/api/chat/conversations/{conversation_id}/messages",
            headers={"X-Chat-Token": "invalid"},
            json={"text": "tomorrow evening"},
        ).status_code == 401
        assert client.get("/api/eval/samples").status_code == 401
        assert client.get("/api/eval/samples", headers={
            "X-Ops-Password": "test-ops-password",
        }).status_code == 200
        share = client.post(
            f"/api/ops/conversations/{conversation_id}/chat-link",
            headers={"X-Ops-Password": "test-ops-password"},
        )
        assert share.status_code == 200
        assert f"conversation_id={conversation_id}" in share.json()["url"]
        assert "#token=" in share.json()["url"]


def test_webhook_requires_configured_shared_secret(monkeypatch):
    monkeypatch.setattr(main, "TMS_WEBHOOK_SECRET", "test-webhook-secret")
    with TestClient(app) as client:
        payload = {"ndr_id": f"hook-{uuid.uuid4().hex}", "awb": f"awb-{uuid.uuid4().hex}"}
        assert client.post("/api/webhooks/tms", json=payload).status_code == 401
        response = client.post("/api/webhooks/tms", json=payload, headers={
            "X-TMS-Webhook-Secret": "test-webhook-secret",
        })
        assert response.status_code == 200


def test_existing_tms_timeline_completes_pending_conversation(monkeypatch):
    conversation_id = f"test-timeline-confirmed-{uuid.uuid4().hex}"
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 22))
    expected_key = ""

    def timeline_for_key(self, awb):
        return {"timeline": [{"idempotency_key": expected_key}]}

    def unexpected_write(*args, **kwargs):
        raise AssertionError("an already-recorded write must not be repeated")

    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conversation_id,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
        })
        client.post(f"/api/eval/conversations/{conversation_id}/messages",
                    json={"text": "tomorrow evening"})
        with SessionLocal() as db:
            conversation = db.get(Conversation, conversation_id)
            pending = conversation.pending_action
            data = {
                "date": pending["delivery_date"],
                "slot": pending["slot"],
                "note": "Customer-confirmed NDR rescue re-attempt",
            }
            digest = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
            expected_key = f"ndr-{conversation.id}-{conversation.ndr.awb}-reattempt-{digest}"[:160]

            monkeypatch.setattr("app.tms.TMS_BASE_URL", "https://tms.invalid")
            monkeypatch.setattr(TmsClient, "get_shipment", timeline_for_key)
            monkeypatch.setattr(TmsClient, "write", unexpected_write)
            assert main.write_action(db, conversation, pending, None)
            assert conversation.state == "resolved"
            assert conversation.outcome == "reattempt"
            assert conversation.pending_action is None
        timeline = client.get(f"/api/ops/conversations/{conversation_id}/timeline")
        assert timeline.status_code == 200
        assert timeline.json()[-1]["event_type"] == "reattempt"


def test_optional_llm_uses_masked_text_and_only_returns_validated_intent(monkeypatch):
    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"content": [{
                "type": "tool_use",
                "input": {"intent": "schedule", "day_offset": 1, "slot": "evening"},
            }]}

    captured = {}

    def fake_post(url, **kwargs):
        captured.update(kwargs)
        return FakeResponse()

    monkeypatch.setattr(llm, "LLM_ENABLED", True)
    monkeypatch.setattr(llm, "ANTHROPIC_API_KEY", "test-api-key")
    monkeypatch.setattr(llm.httpx, "post", fake_post)
    result = llm.understand(
        "I am Rudresh, tomorrow evening",
        "CUSTOMER_NOT_REACHABLE",
        None,
        [{"sender": "customer", "text": "My name is Rudresh"}],
        ["Rudresh"],
    )
    serialized = json.dumps(captured["json"])
    assert result == {"intent": "schedule", "day_offset": 1, "slot": "evening"}
    assert "Rudresh" not in serialized


def test_optional_llm_filters_private_history_and_only_returns_replies_for_questions(monkeypatch):
    class FakeResponse:
        def __init__(self, tool_input):
            self.tool_input = tool_input

        def raise_for_status(self):
            pass

        def json(self):
            return {"content": [{"type": "tool_use", "input": self.tool_input}]}

    captured = []
    responses = iter([
        {"intent": "question", "reply": "I’m the delivery assistant."},
        {"intent": "schedule", "reply": "I’m the delivery assistant.", "day_offset": 1},
    ])

    def fake_post(url, **kwargs):
        captured.append(kwargs)
        return FakeResponse(next(responses))

    monkeypatch.setattr(llm, "LLM_ENABLED", True)
    monkeypatch.setattr(llm, "ANTHROPIC_API_KEY", "test-api-key")
    monkeypatch.setattr(llm.httpx, "post", fake_post)
    recent_history = [
        {"sender": "assistant", "text": "Choose a day in the next 3 days."},
        {"sender": "customer", "text": "Who are you?"},
    ]

    question = llm.understand(
        "Who are you?", "CUSTOMER_NOT_REACHABLE", None, recent_history, []
    )
    schedule = llm.understand(
        "tomorrow", "CUSTOMER_NOT_REACHABLE", None, [], []
    )

    assert question == {"intent": "question", "reply": "I’m the delivery assistant."}
    assert schedule == {"intent": "schedule", "day_offset": 1}
    assert "next 3 days" not in captured[0]["json"]["system"]
    assert llm.understand(
        "after 6?", "CUSTOMER_NOT_REACHABLE", None, recent_history, []
    ) is None
    assert len(captured) == 2


def test_customer_question_uses_llm_reply_with_unset_message_timestamp(monkeypatch):
    conversation_id = f"test-llm-question-{uuid.uuid4().hex}"

    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"content": [{
                "type": "tool_use",
                "input": {
                    "intent": "question",
                    "reply": "I’m the assistant helping with your delivery.",
                },
            }]}

    original_create_message = main.create_message

    def create_message_with_unset_customer_timestamp(db, conversation_id, sender, text):
        message = original_create_message(db, conversation_id, sender, text)
        if sender == "customer":
            message.created_at = None
        return message

    monkeypatch.setattr(main, "create_message", create_message_with_unset_customer_timestamp)
    monkeypatch.setattr(main, "LLM_ENABLED", True)
    monkeypatch.setattr(llm, "LLM_ENABLED", True)
    monkeypatch.setattr(llm, "ANTHROPIC_API_KEY", "test-api-key")
    monkeypatch.setattr(llm.httpx, "post", lambda url, **kwargs: FakeResponse())

    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conversation_id,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
        })
        response = client.post(
            f"/api/eval/conversations/{conversation_id}/messages",
            json={"text": "Who are you?"},
        )

    assert response.status_code == 200
    assert response.json()["reply"] == "I’m the assistant helping with your delivery."


def test_tms_poll_skips_malformed_records_without_dropping_valid_records(monkeypatch):
    valid_id = f"valid-ndr-{uuid.uuid4().hex}"

    async def no_poll():
        await asyncio.Event().wait()

    def list_page(self, page=1, per_page=50):
        return {
            "data": [
                {"ndr_id": "missing-awb"},
                {"ndr_id": "bad-customer", "awb": "bad-awb", "customer": "not-an-object"},
                {
                    "ndr_id": valid_id,
                    "awb": f"valid-awb-{uuid.uuid4().hex}",
                    "reason_code": "CUSTOMER_NOT_REACHABLE",
                    "customer": {"name": "Test Customer"},
                    "address": {"city": "Test City"},
                },
            ],
        }

    monkeypatch.setattr(TmsClient, "list_ndrs", list_page)
    monkeypatch.setattr(main, "background_polling", no_poll)
    with TestClient(app):
        assert main.poll_tms(full_sweep=True) == 1
        with SessionLocal() as db:
            assert db.scalar(select(NdrEvent).where(NdrEvent.ndr_id == valid_id)) is not None


def test_confirming_conversations_get_reminder_then_handoff_ack(monkeypatch):
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 23))
    conversation_id = f"test-reminder-confirming-{uuid.uuid4().hex}"
    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conversation_id,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
        })
        client.post(f"/api/eval/conversations/{conversation_id}/messages",
                    json={"text": "tomorrow evening"})
        with SessionLocal() as db:
            conversation = db.get(Conversation, conversation_id)
            conversation.updated_at = datetime.now(timezone.utc) - timedelta(minutes=25)
            db.commit()

        assert main.process_reminders()["reminders_sent"] == 1
        with SessionLocal() as db:
            conversation = main.get_conversation(db, conversation_id)
            assert conversation.state == "confirming"
            assert conversation.reminder_sent
            assert "Please confirm" in conversation.messages[-1].text
            conversation.updated_at = datetime.now(timezone.utc) - timedelta(minutes=40)
            db.commit()

        assert main.process_reminders()["handed_to_ops"] == 1
        with SessionLocal() as db:
            conversation = main.get_conversation(db, conversation_id)
            assert conversation.state == "handed_to_ops"
            assert any("operations team member will help" in item.text for item in conversation.messages)


def test_negation_actionable_abuse_and_language_stability(monkeypatch):
    base_date = date(2026, 12, 22)
    monkeypatch.setattr(main.agent, "today_ist", lambda: base_date)
    cod_id = f"test-negated-cod-{uuid.uuid4().hex}"
    refused_id = f"test-negated-rto-{uuid.uuid4().hex}"
    abuse_id = f"test-actionable-abuse-{uuid.uuid4().hex}"
    hindi_id = f"test-short-hindi-{uuid.uuid4().hex}"
    with TestClient(app) as client:
        for conversation_id, reason, language in (
            (cod_id, "COD_NOT_READY", "en"),
            (refused_id, "CUSTOMER_REFUSED", "en"),
            (abuse_id, "CUSTOMER_NOT_REACHABLE", "en"),
            (hindi_id, "CUSTOMER_NOT_REACHABLE", "hi"),
        ):
            client.post("/api/eval/conversations", json={
                "conversation_id": conversation_id, "reason_code": reason, "language": language,
            })

        cod = client.post(f"/api/eval/conversations/{cod_id}/messages",
                          json={"text": "I don't want to pay online"}).json()
        assert cod["state"] == "collecting"
        assert cod["conversation"]["pending_action"] is None

        refused = client.post(f"/api/eval/conversations/{refused_id}/messages",
                              json={"text": "dont cancel, deliver it"}).json()
        assert refused["state"] == "collecting"
        assert refused["conversation"]["pending_action"]["action"] == "reattempt"

        actionable = client.post(f"/api/eval/conversations/{abuse_id}/messages",
                                 json={"text": "This is bekaar, deliver tomorrow evening"}).json()
        assert actionable["state"] == "confirming"
        assert actionable["conversation"]["pending_action"]["action"] == "reattempt"

        short_reply = client.post(f"/api/eval/conversations/{hindi_id}/messages",
                                  json={"text": "ok"}).json()
        assert short_reply["conversation"]["language"] == "hi"


def test_confirmed_schedule_keeps_original_calendar_date(monkeypatch):
    conversation_id = f"test-fixed-date-{uuid.uuid4().hex}"
    current_date = [date(2026, 12, 22)]
    monkeypatch.setattr(main.agent, "today_ist", lambda: current_date[0])
    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conversation_id,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
        })
        proposed = client.post(f"/api/eval/conversations/{conversation_id}/messages",
                               json={"text": "tomorrow evening"}).json()
        assert proposed["conversation"]["pending_action"]["delivery_date"] == "2026-12-23"
        current_date[0] = date(2026, 12, 23)
        confirmed = client.post(f"/api/eval/conversations/{conversation_id}/messages",
                                json={"text": "yes"}).json()
        assert confirmed["state"] == "resolved"
        with SessionLocal() as db:
            write = db.scalar(select(TmsWrite).where(TmsWrite.conversation_id == conversation_id))
            assert write.payload["date"] == "2026-12-23"
