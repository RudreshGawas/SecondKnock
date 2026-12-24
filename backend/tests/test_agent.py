from datetime import date

from app import agent


def test_stop_is_precise_and_does_not_opt_out_abuse():
    assert agent.detect_stop("STOP")
    assert agent.detect_stop("stop bhejna band karo")
    assert not agent.detect_stop("stop wasting my time")
    assert agent.is_abusive("stop wasting my time")


def test_confirmation_supports_common_languages():
    assert agent.is_yes("Yes, correct")
    assert agent.is_yes("Haan sahi hai")
    assert agent.is_yes("हाँ, सही है")
    assert agent.is_yes("ஆம், சரி")
    assert agent.is_no("No, please change it")


def test_date_and_slot_extraction_from_mixed_language():
    assert agent.parse_date_offset("Main ghar pe nahi tha, parso subah theek hai") == 2
    assert agent.parse_date_offset("कल शाम को") == 1
    assert agent.parse_date_offset("day after tomorrow in the evening") == 2
    assert agent.parse_date_offset("I can come in 2 days") == 2
    assert agent.parse_date_offset("நாளை மறுநாள்") == 2
    assert agent.parse_slot("deliver day after tomorrow in the evening") == "evening"
    assert agent.parse_slot("நாளை காலை") == "morning"


def test_reattempt_dates_use_ist_day_and_exclude_sunday(monkeypatch):
    class FrozenDate:
        @staticmethod
        def today_ist():
            return date(2026, 12, 25)  # Friday

    monkeypatch.setattr(agent, "today_ist", FrozenDate.today_ist)
    assert agent.valid_delivery_date(1)  # Saturday
    assert not agent.valid_delivery_date(2)  # Sunday
    assert not agent.valid_delivery_date(4)


def test_address_parser_rejects_short_pincode_and_masks_pii():
    assert agent.parse_address("Flat 302 near SBI, pincode 56003")["invalid_pincode"] == "56003"
    missing_landmark = agent.parse_address("Flat 302, pincode 560038")
    assert missing_landmark["missing_fields"] == ["landmark"]
    parsed = agent.parse_address("Flat 302, Shanti Apartments, Reliance Fresh ke paas, pincode 560038")
    assert parsed == {
        "line1": "Flat 302, Shanti Apartments",
        "landmark": "Reliance Fresh",
        "pincode": "560038",
    }
    tamil = agent.parse_address("B-17, Green Park Extension, Hanuman temple அருகில், பின்கோடு 600018")
    assert tamil == {
        "line1": "B-17, Green Park Extension",
        "landmark": "Hanuman temple",
        "pincode": "600018",
    }
    masked = agent.mask_pii(
        "Call 9876543210 at rudresh@example.com, 560038",
        ["Rudresh"],
    )
    assert "9876543210" not in masked
    assert "rudresh@example.com" not in masked
    assert "560038" not in masked


def test_agent_handles_tamil_prepaid_and_does_not_misclassify_normal_text_as_abuse():
    assert agent.create_pending_action(
        "COD_NOT_READY", "பணம் இல்லை. ஆன்லைனில் செலுத்தலாமா?", {}, ""
    ) == {"action": "prepaid"}
    assert agent.parse_slot("நாளை மறுநாள் மதியம்") == "afternoon"
    assert not agent.is_abusive("I was travelling. Deliver tomorrow in the afternoon please")
    assert agent.detect_language("ஆம், சரி") == "ta"
    assert agent.detect_language("हाँ, ठीक है") == "hi"
    assert agent.detect_language("Haan sahi hai") == "hinglish"
    assert agent.is_off_topic("Aaj match kaun jeeta?")
    assert not agent.is_off_topic("tomorrow evening")
