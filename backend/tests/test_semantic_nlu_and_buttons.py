import uuid
from datetime import date

from fastapi.testclient import TestClient

from app import main, nlu
from app.main import app


def test_semantic_classifier_paraphrases_typos_and_off_topic(monkeypatch):
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 25))
    prepaid = nlu.classify_intent("share payment link via gpay please", "COD_NOT_READY")
    assert prepaid["intent"] == "prepaid"
    assert prepaid["confidence"] >= 0.42

    rto = nlu.classify_intent("parcel galti se place hua return karo", "CUSTOMER_REFUSED")
    assert rto["intent"] == "rto"
    assert rto["confidence"] >= 0.42

    refund = nlu.classify_intent("kuch discount milega kya", "COD_NOT_READY")
    assert refund["intent"] == "refund"
    assert refund["confidence"] >= 0.28

    off_topic = nlu.classify_intent("who won the cricket match today", "CUSTOMER_NOT_REACHABLE")
    assert off_topic["intent"] == "off_topic"
    assert off_topic["confidence"] == 0.0


def test_quick_replies_button_flow_and_nlu_misses_endpoint(monkeypatch):
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 25))
    conv_id = f"test-qr-{uuid.uuid4().hex}"
    disambig_id = f"test-disambig-{uuid.uuid4().hex}"

    with TestClient(app) as client:
        created = client.post("/api/eval/conversations", json={
            "conversation_id": conv_id,
            "reason_code": "COD_NOT_READY",
            "language": "en",
        }).json()
        assert created["quick_replies"]
        assert any("prepaid" in btn["value"].lower() for btn in created["quick_replies"])

        # Tap the first quick-reply button ("switch to prepaid")
        step1 = client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": created["quick_replies"][0]["value"]},
        ).json()
        assert step1["state"] == "confirming"
        assert len(step1["quick_replies"]) == 2

        # Tap the confirmation button ("Yes")
        step2 = client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": step1["quick_replies"][0]["value"]},
        ).json()
        assert step2["state"] == "resolved"
        assert step2["outcome"] == "prepaid"
        assert step2["quick_replies"] == []

        # Unseen paraphrase with no exact rule keyword -> hits semantic matcher or disambiguation.
        client.post("/api/eval/conversations", json={
            "conversation_id": disambig_id,
            "reason_code": "COD_NOT_READY",
            "language": "hinglish",
        })
        res = client.post(
            f"/api/eval/conversations/{disambig_id}/messages",
            json={"text": "transfer karna tha, payment option bhejo"},
        ).json()
        assert res["state"] in {"confirming", "collecting"}
        assert res["conversation"]["redirect_count"] == 0
        assert res["quick_replies"]

        misses = client.get("/api/ops/nlu-misses")
        assert misses.status_code == 200
        body = misses.json()
        assert body["pii_included"] is False
        assert "counts" in body and "review_queue" in body
        assert (body["counts"]["semantic_matches"] + body["counts"]["disambiguations"]) >= 1

        demo = client.post("/api/ops/demo-chat", json={"reason_code": "COD_NOT_READY", "language": "hi"})
        assert demo.status_code == 200
        demo_body = demo.json()
        assert demo_body["state"] == "collecting"
        assert demo_body["language"] == "hi"
        assert demo_body["chat_token"]
        assert demo_body["quick_replies"]
