import uuid
from datetime import date

from fastapi.testclient import TestClient

from app import agent, main
from app.main import app


def test_stop_with_trailing_again_and_cod_slot_priority(monkeypatch):
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 25))
    assert agent.detect_stop("dont message me again") is True
    assert agent.detect_stop("do not text me anymore") is True
    assert agent.detect_stop("stop calling me again.") is True
    assert agent.detect_stop("stop wasting my time") is False

    # Customer saying "no cash right now, I'll take it tomorrow morning" wants a reattempt, NOT prepaid.
    act = agent.create_pending_action(
        "COD_NOT_READY",
        "abhi cash nahi hai bhai, kal morning le lunga",
        {},
        "",
    )
    assert act is not None
    assert act["action"] == "reattempt"
    assert act["day_offset"] == 1
    assert act["slot"] == "morning"

    # Explicit online/UPI still takes prepaid priority.
    act_prepaid = agent.create_pending_action("COD_NOT_READY", "UPI link bhej do kal", {}, "")
    assert act_prepaid == {"action": "prepaid"}


def test_hinglish_no_comma_address_tanglish_and_deferral(monkeypatch):
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 25))

    addr_hi = agent.parse_address("mera ghar flat 502 shanti nagar mandir ke paas 400013")
    assert addr_hi is not None
    assert "502" in addr_hi["line1"]
    assert addr_hi["landmark"] == "mandir"
    assert "missing_fields" not in addr_hi

    addr_ta = agent.parse_address("no 14 anna salai, lic building pakkathil 600002")
    assert addr_ta is not None
    assert "14" in addr_ta["line1"]
    assert "lic building" in addr_ta["landmark"]
    assert "missing_fields" not in addr_ta

    ta_sched = agent.create_pending_action("CUSTOMER_NOT_REACHABLE", "naalai kaalai anuppunga", {}, "")
    assert ta_sched is not None
    assert ta_sched["action"] == "reattempt"
    assert ta_sched["day_offset"] == 1
    assert ta_sched["slot"] == "morning"

    assert agent.detect_language("naan online pay pannuren") == "ta"
    assert agent.detect_language("naan order pannala, thiruppi anuppunga") == "ta"
    assert agent.mentions_out_of_window_date("salary 1st ko aayegi, tab bhej dena") is True


def test_brand_filter_runs_before_limit_and_csv_neutralizes_formulas():
    target_brand = f"=EvilBrand-{uuid.uuid4().hex[:5]}"
    other_brand = f"OtherBrand-{uuid.uuid4().hex[:5]}"
    target_id = f"test-brand-old-{uuid.uuid4().hex}"

    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": target_id,
            "awb": f"AWB-OLD-{uuid.uuid4().hex[:6]}",
            "brand": target_brand,
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "language": "en",
        })
        # Create newer rows so target_id would fall outside limit=1 if brand filter ran after LIMIT.
        for i in range(3):
            client.post("/api/eval/conversations", json={
                "conversation_id": f"test-brand-new-{i}-{uuid.uuid4().hex}",
                "awb": f"AWB-NEW-{i}-{uuid.uuid4().hex[:5]}",
                "brand": other_brand,
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "language": "en",
            })

        res = client.get("/api/ops/conversations", params={"status": "all", "brand": target_brand, "limit": 1})
        assert res.status_code == 200
        assert len(res.json()) == 1
        assert res.json()[0]["id"] == target_id

        exported = client.get("/api/ops/export.csv", params={"status": "all", "brand": target_brand})
        assert exported.status_code == 200
        # Formula-injection cell must be prefixed with a single quote.
        assert f"'{target_brand}" in exported.text


def test_address_missing_only_landmark_gives_specific_prompt():
    conv_id = f"test-addr-lm-{uuid.uuid4().hex}"
    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conv_id,
            "reason_code": "ADDRESS_ISSUE",
            "language": "en",
        })
        res = client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "House no 430/1, baherilwada keri sattari goa , 403505"},
        ).json()
        assert res["state"] == "collecting"
        assert "430/1" in res["reply"]
        assert "403505" in res["reply"]
        assert "landmark" in res["reply"].lower()
        assert "house or flat number" not in res["reply"].lower()

        # Sending only the landmark completes the address!
        step2 = client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "near Mahadev Temple"},
        ).json()
        assert step2["state"] == "confirming"
        assert step2["conversation"]["pending_action"]["pincode"] == "403505"


def test_reattempt_with_only_day_asks_only_for_slot(monkeypatch):
    monkeypatch.setattr(main.agent, "today_ist", lambda: date(2026, 12, 25))
    conv_id = f"test-only-day-{uuid.uuid4().hex}"
    with TestClient(app) as client:
        client.post("/api/eval/conversations", json={
            "conversation_id": conv_id,
            "reason_code": "COD_NOT_READY",
            "language": "en",
        })
        res = client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "ok mon 28 dec"},
        ).json()
        assert res["state"] == "collecting"
        assert "Mon 28 Dec" in res["reply"]
        assert "slot" in res["reply"].lower()
        assert "next 3 days" not in res["reply"].lower()
        assert len(res["quick_replies"]) == 3
