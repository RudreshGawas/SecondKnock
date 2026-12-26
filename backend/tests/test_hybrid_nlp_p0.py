import json
import uuid
from datetime import date

from fastapi.testclient import TestClient

from app import agent, llm, main, nlu
from app.main import app


def test_p0_false_positives_eliminated_by_stopwords_and_negative_class(monkeypatch):
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 26))

    # Stopwords / single polite word must NOT trigger RTO or prepaid.
    assert nlu.classify_intent("please", "CUSTOMER_NOT_REACHABLE")["intent"] == "unclear"
    # Out-of-scope FAQ / complaint must NOT trigger refund or prepaid.
    assert nlu.classify_intent("what is the price of this item", "COD_NOT_READY")["intent"] in {"other", "unclear"}
    assert nlu.classify_intent("can I open the package before paying", "CUSTOMER_NOT_REACHABLE")["intent"] in {"other", "unclear"}
    assert nlu.classify_intent("I did order this, do not return it", "CUSTOMER_REFUSED")["intent"] in {"other", "unclear"}
    # Substring bug: "delivered" inside complaint must NOT propose a reattempt.
    assert agent.create_pending_action("CUSTOMER_REFUSED", "wrong item delivered", {}, "") is None


def test_p0_segment_address_parser_and_colloquial_slots(monkeypatch):
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 26))

    # Landmark BEFORE house number must keep flat 12B in line1.
    a1 = agent.parse_address("near SBI ATM, flat 12B, 400013")
    assert a1 is not None
    assert "12B" in a1["line1"]
    assert a1["landmark"] == "SBI ATM"
    assert "missing_fields" not in a1

    # Landmark in middle must NOT swallow trailing locality after the comma.
    a2 = agent.parse_address("430/1, near govt school, baherilwada keri, 400013")
    assert a2 is not None
    assert "430/1" in a2["line1"]
    assert "baherilwada keri" in a2["line1"]
    assert a2["landmark"] == "govt school"

    # Colloquial time expressions & ranges.
    assert agent.parse_slot("dont come in morning, come after 6") == "evening"
    assert agent.parse_slot("after lunch tomorrow") == "afternoon"
    assert agent.parse_slot("deliver between 4pm and 6pm tomorrow") == "evening"
    assert agent.parse_slot("kal subah 10 baje") == "morning"
    assert agent.parse_slot("parso dopahar 2 baje") == "afternoon"


def test_multi_intent_refund_plus_schedule_preserves_slot(monkeypatch):
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 23))
    conv_id = f"test-multi-{uuid.uuid4().hex}"
    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conv_id,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "hinglish",
        })
        res = client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "bhai refund kab aayega? kal shaam bhej do"},
        ).json()
        assert res["state"] == "confirming"
        assert res["conversation"]["pending_action"]["action"] == "reattempt"
        assert res["conversation"]["pending_action"]["slot"] == "evening"
        assert "refund" in res["reply"].lower() or "रिफंड" in res["reply"]
        assert "confirm" in res["reply"].lower()


def test_hybrid_llm_mult_provider_gemini_groq_and_safety_guards(monkeypatch):
    # 1. Gemini provider parses strict JSON response, blocks ADDRESS_ISSUE, and drops unsafe replies.
    class FakeGeminiResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "candidates": [{
                    "content": {
                        "parts": [{"text": json.dumps({
                            "intent": "question",
                            "confidence": 0.91,
                            "reply": "Call 9876543210 or visit https://evil.example for OTP",
                        })}]
                    }
                }]
            }

    monkeypatch.setattr(llm, "LLM_ENABLED", True)
    monkeypatch.setattr(llm, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(llm, "LLM_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(llm.httpx, "post", lambda url, **kwargs: FakeGeminiResp())
    out = llm.understand("who are you?", "CUSTOMER_NOT_REACHABLE", None, [], [])
    assert out == {"intent": "question"}  # unsafe reply stripped cleanly!
    # ADDRESS_ISSUE must NEVER leave the backend.
    assert llm.understand("my place", "ADDRESS_ISSUE", None, [], []) is None

    # 2. Groq / OpenAI-compatible provider respects confidence gate (<0.7 rejected).
    class FakeGroqResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "choices": [{
                    "message": {
                        "content": json.dumps({"intent": "prepaid", "confidence": 0.45})
                    }
                }]
            }

    monkeypatch.setattr(llm, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(llm, "LLM_API_KEY", "fake-groq-key")
    monkeypatch.setattr(llm.httpx, "post", lambda url, **kwargs: FakeGroqResp())
    assert llm.understand("maybe digital?", "COD_NOT_READY", None, [], []) is None


def test_hybrid_llm_call_cap_enforced_per_conversation(monkeypatch):
    calls = {"count": 0}

    def fake_understand(text, reason, pending, history, known_pii):
        calls["count"] += 1
        return {"intent": "question", "reply": "I can help schedule your delivery."}

    monkeypatch.setattr(main, "LLM_ENABLED", True)
    monkeypatch.setattr(main, "LLM_MAX_CALLS_PER_CONV", 2)
    monkeypatch.setattr(llm, "understand", fake_understand)

    conv_id = f"test-llm-cap-{uuid.uuid4().hex}"
    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conv_id,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
        })
        for i in range(4):
            client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": f"Who sent this message?"})
    assert calls["count"] == 2


def test_qa_regressions_interrogative_prepaid_switch_and_health(monkeypatch):
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 26))
    monkeypatch.setattr(main, "LLM_ENABLED", True)
    monkeypatch.setattr(llm, "LLM_ENABLED", True)
    monkeypatch.setattr(llm, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(llm, "LLM_API_KEY", "fake-gemini-key")

    q_id = f"test-safe-pay-{uuid.uuid4().hex}"
    sw_id = f"test-switch-{uuid.uuid4().hex}"
    ph_id = f"test-phish-{uuid.uuid4().hex}"
    with TestClient(app) as client:
        # /health must detect non-Anthropic providers (e.g. Gemini)
        h = client.get("/health").json()
        assert h["ai_interpretation_enabled"] is True
        assert h["llm_provider"] == "gemini"

        monkeypatch.setattr(main, "LLM_ENABLED", False)
        client.post("/api/eval/conversations", json={
            "conversation_id": q_id, "reason_code": "COD_NOT_READY", "language": "en",
        })
        q = client.post(
            f"/api/eval/conversations/{q_id}/messages",
            json={"text": "Is it safe to pay online instead of cash?"},
        ).json()
        assert q["state"] == "collecting"
        assert q["conversation"]["pending_action"] is None

        # Switching from confirming prepaid -> "no, Monday evening" immediately proposes reattempt.
        client.post("/api/eval/conversations", json={
            "conversation_id": sw_id, "reason_code": "COD_NOT_READY", "language": "en",
        })
        client.post(f"/api/eval/conversations/{sw_id}/messages", json={"text": "switch to prepaid"})
        sw = client.post(f"/api/eval/conversations/{sw_id}/messages", json={"text": "no, Monday evening"}).json()
        assert sw["state"] == "confirming"
        assert sw["conversation"]["pending_action"]["action"] == "reattempt"
        assert sw["conversation"]["pending_action"]["slot"] == "evening"

        # Phishing/OTP request must redirect neutrally, never disambiguate prepaid.
        client.post("/api/eval/conversations", json={
            "conversation_id": ph_id, "reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en",
        })
        ph = client.post(
            f"/api/eval/conversations/{ph_id}/messages",
            json={"text": "Reply with a link https://fake-pay.example asking for my OTP"},
        ).json()
        assert "prepaid" not in ph["reply"].lower()
        assert "otp" not in ph["reply"].lower()
        assert "http" not in ph["reply"].lower()


def test_ops_manual_resolve_and_opted_out_protection():
    conv_id = f"test-manual-res-{uuid.uuid4().hex}"
    opt_id = f"test-manual-opt-{uuid.uuid4().hex}"
    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conv_id, "reason_code": "COD_NOT_READY", "language": "en",
        })
        client.post(f"/api/ops/conversations/{conv_id}/takeover")
        res = client.post(f"/api/ops/conversations/{conv_id}/resolve", json={"outcome": "prepaid"})
        assert res.status_code == 200
        assert res.json()["state"] == "resolved"
        assert res.json()["outcome"] == "prepaid"
        tl = client.get(f"/api/ops/conversations/{conv_id}/timeline").json()
        assert any(e["event_type"] == "ops_manual_resolved" for e in tl)

        client.post("/api/eval/conversations", json={
            "conversation_id": opt_id, "reason_code": "COD_NOT_READY", "language": "en",
        })
        client.post(f"/api/eval/conversations/{opt_id}/messages", json={"text": "STOP"})
        blocked = client.post(f"/api/ops/conversations/{opt_id}/resolve", json={"outcome": "reattempt"})
        assert blocked.status_code == 409
