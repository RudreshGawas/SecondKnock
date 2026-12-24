import re
import unicodedata
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def today_ist():
    return datetime.now(IST).date()

REASON_OPENINGS = {
    "CUSTOMER_NOT_REACHABLE": "We could not reach you for your delivery. What day and delivery slot work for you?",
    "ADDRESS_ISSUE": "We could not verify the delivery address. Please share the house/flat number, a landmark, and your 6-digit pincode.",
    "FUTURE_DELIVERY_REQUESTED": "Which day and delivery slot would suit you?",
    "CUSTOMER_REFUSED": "We could not complete the delivery. Would you still like it, or did you not place this order?",
    "COD_NOT_READY": "Cash was not available at delivery. Would you prefer to switch to prepaid or choose another delivery day?",
}

OPENINGS = {
    "hi": {
        "CUSTOMER_NOT_REACHABLE": "हम आपसे संपर्क नहीं कर पाए। डिलीवरी के लिए कौन-सा दिन और समय ठीक रहेगा?",
        "ADDRESS_ISSUE": "पता अधूरा है। कृपया घर/फ्लैट नंबर, पास की जगह और 6 अंकों का पिनकोड भेजें।",
        "FUTURE_DELIVERY_REQUESTED": "कृपया बताएं कौन-सा दिन और समय ठीक रहेगा?",
        "CUSTOMER_REFUSED": "डिलीवरी नहीं हो पाई। क्या आप पार्सल लेना चाहते हैं, या आपने ऑर्डर नहीं किया था?",
        "COD_NOT_READY": "डिलीवरी के समय नकद उपलब्ध नहीं था। क्या आप ऑनलाइन भुगतान करना चाहेंगे या दूसरा दिन चुनेंगे?",
    },
    "ta": {
        "CUSTOMER_NOT_REACHABLE": "உங்களைத் தொடர்புகொள்ள முடியவில்லை. எந்த நாளில், எந்த நேரத்தில் வரலாம்?",
        "ADDRESS_ISSUE": "முகவரி முழுமையில்லை. வீட்டு எண், அருகிலுள்ள அடையாளம், 6 இலக்க அஞ்சல் குறியீட்டை அனுப்புங்கள்.",
        "FUTURE_DELIVERY_REQUESTED": "எந்த நாள், எந்த நேரம் உங்களுக்கு வசதியாக இருக்கும்?",
        "CUSTOMER_REFUSED": "டெலிவரி செய்ய முடியவில்லை. பார்சல் வேண்டுமா, அல்லது இந்த ஆர்டரை நீங்கள் செய்யவில்லையா?",
        "COD_NOT_READY": "டெலிவரி நேரத்தில் பணம் தயாராக இல்லை. ஆன்லைனில் செலுத்த விரும்புகிறீர்களா அல்லது வேறு நாளைத் தேர்வு செய்கிறீர்களா?",
    },
    "hinglish": {
        "CUSTOMER_NOT_REACHABLE": "Aapse contact nahi ho paya. Delivery ke liye kaunsa din aur slot theek rahega?",
        "ADDRESS_ISSUE": "Address complete nahi hai. House/flat number, landmark aur 6-digit pincode bhej dijiye.",
        "FUTURE_DELIVERY_REQUESTED": "Kaunsa din aur delivery slot aapke liye theek rahega?",
        "CUSTOMER_REFUSED": "Delivery nahi ho paayi. Kya aap parcel lena chahenge, ya aapne order nahi kiya tha?",
        "COD_NOT_READY": "Delivery ke waqt cash available nahi tha. Online payment ya doosra delivery day pasand karenge?",
    },
}

YES_WORDS = {
    "yes", "yeah", "yep", "correct", "confirm", "confirmed", "ok", "okay", "sure",
    "haan", "han", "ha", "sahi", "theek", "bilkul", "ji", "हाँ", "हां", "सही", "ठीक",
    "ஆம்", "சரி", "ஆமாம்", "ஆம் சரி",
}
NO_WORDS = {"no", "nope", "wrong", "change", "nahin", "nahi", "नहीं", "வேண்டாம்"}
ABUSE_WORDS = {"idiot", "useless", "stupid", "pagal", "bewakoof", "bekaar", "bekar", "moron"}
REFUND_WORDS = {"refund", "discount", "cashback", "money back", "रिफंड", "छूट"}
STOP_RE = re.compile(
    r"^\s*(?:stop|unsubscribe|opt\s*out|(?:stop\s+(?:messaging|texting|calling)(?:\s+me)?|"
    r"don't\s+(?:message|text|call)\s+me|do\s+not\s+contact\s+me)|"
    r"stop\s+(?:bhejna\s+)?band\s+karo|(?:message|text|call)\s+mat\s+karo|"
    r"bhejna\s+band\s+karo|बंद\s+करो)\s*[.!।]?\s*$",
    re.IGNORECASE,
)


def detect_stop(text: str) -> bool:
    return bool(STOP_RE.fullmatch(text or ""))


def is_abusive(text: str) -> bool:
    low = unicodedata.normalize("NFKC", text or "").lower()
    words = set(re.findall(r"[a-zA-Z]+", low))
    abusive_phrases = (
        "stop wasting my time", "dimaag mat khao", "dimag mat khao",
        "pareshan mat karo", "परेशान मत करो", "बेकार", "तंग मत करो", "தொல்லை செய்யாதீர்கள்",
        "பயனற்றவர்கள்", "go away", "go to hell", "worst company", "stop disturbing",
    )
    return any(token.startswith(term) for token in words for term in ABUSE_WORDS) or any(
        phrase in low for phrase in abusive_phrases
    )


def mask_pii(text: str, known_values: list[str] | None = None) -> str:
    masked = text or ""
    for value in sorted((v for v in (known_values or []) if v and len(v) > 2), key=len, reverse=True):
        masked = re.sub(re.escape(value), "[ADDRESS]", masked, flags=re.IGNORECASE)
    masked = re.sub(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", "[EMAIL]", masked)
    masked = re.sub(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{9}(?!\d)", "[PHONE]", masked)
    masked = re.sub(r"\b\d{6}\b", "[PINCODE]", masked)
    return masked


def normalize_language(language: str | None) -> str:
    value = (language or "").lower()
    if value in {"hi", "hindi"}:
        return "hi"
    if value in {"ta", "tamil"}:
        return "ta"
    if value in {"hinglish", "hi-latn", "en-in"}:
        return "hinglish"
    return "en"


def detect_language(text: str) -> str:
    if re.search(r"[\u0B80-\u0BFF]", text or ""):
        return "ta"
    if re.search(r"[\u0900-\u097F]", text or ""):
        return "hi"
    if re.search(r"\b(haan|han|nahi|nahin|sahi|theek|parso|kal|aaj|bhej|aap|chahiye)\b",
                 (text or "").lower()):
        return "hinglish"
    return "en"


def is_off_topic(text: str) -> bool:
    low = unicodedata.normalize("NFKC", text or "").lower()
    if re.search(r"\b(match|cricket|football|movie|weather|politics)\b", low):
        return True
    if parse_date_offset(low) is not None or parse_slot(low) is not None:
        return False
    delivery_terms = (
        "delivery", "deliver", "parcel", "shipment", "address", "pincode", "order",
        "online", "prepaid", "pay", "cash", "return", "cancel", "yes", "haan",
        "chahiye", "வேண்டும்", "ஆம்", "डिलीवरी", "ऑर्डर", "भेज",
    )
    return not any(term in low for term in delivery_terms)


def opening_message(reason: str, language: str | None) -> str:
    lang = normalize_language(language)
    if not language:
        return REASON_OPENINGS.get(reason, "We can help with your delivery. What would work for you?") + " Hinglish: " + OPENINGS["hinglish"].get(reason, "")
    return OPENINGS.get(lang, {}).get(reason, REASON_OPENINGS.get(reason, "We can help with your delivery. What would work for you?"))


def parse_date_offset(text: str) -> int | None:
    low = unicodedata.normalize("NFKC", text or "").lower()
    patterns = [
        (2, r"\b(day after tomorrow|parso)\b|परसों|நாளை\s*மறுநாள்"),
        (3, r"\b(in three days|after three days|3 days later|teen din baad)\b|तीन दिन बाद"),
        (1, r"\b(tomorrow|kal)\b|कल|நாளை"),
        (0, r"\b(today|aaj)\b|आज|இன்று"),
    ]
    for offset, pattern in patterns:
        if re.search(pattern, low):
            return offset
    match = re.search(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b", low)
    if match:
        day, month, year = int(match.group(1)), int(match.group(2)), match.group(3)
        year_value = int(year) if year else today_ist().year
        if year_value < 100:
            year_value += 2000
        try:
            target = datetime(year_value, month, day, tzinfo=IST).date()
            offset = (target - today_ist()).days
            return offset if 0 <= offset <= 3 else None
        except ValueError:
            return None
    numeric_offset = re.search(
        r"\b(?:in|after|within)\s*(\d)\s*days?\b|\b(\d)\s*days?\s*(?:later|from now)\b|\b(\d)\s*din\s*baad\b|(\d)\s*நாட்களில்",
        low,
    )
    if numeric_offset:
        offset = int(next(value for value in numeric_offset.groups() if value is not None))
        return offset if 0 <= offset <= 3 else None
    hindi_numeric = {"एक दिन बाद": 1, "दो दिन बाद": 2, "तीन दिन बाद": 3}
    for phrase, offset in hindi_numeric.items():
        if phrase in low:
            return offset
    english_numeric = {"in one day": 1, "in two days": 2, "in three days": 3,
                       "after one day": 1, "after two days": 2, "after three days": 3}
    for phrase, offset in english_numeric.items():
        if phrase in low:
            return offset
    return None


def valid_delivery_date(offset: int) -> bool:
    target = today_ist() + timedelta(days=offset)
    return 0 <= offset <= 3 and target.weekday() != 6


def parse_slot(text: str) -> str | None:
    low = unicodedata.normalize("NFKC", text or "").lower()
    if re.search(r"\b(morning|subah)\b|सुबह|காலை", low):
        return "morning"
    if re.search(r"\b(afternoon|dopahar)\b|दोपहर|பிற்பகல்|மதியம்|நண்பகல்", low):
        return "afternoon"
    if re.search(r"\b(evening|shaam|night)\b|शाम|रात|மாலை|இரவு", low):
        return "evening"
    return None


def is_yes(text: str) -> bool:
    low = unicodedata.normalize("NFKC", (text or "").strip().lower())
    return low in YES_WORDS or bool(re.fullmatch(
        r"(?:yes|yeah|correct|confirm|ok(?:ay)?|haan|han|ha|sahi|theek|ji|हाँ|हां|सही|ठीक|ஆம்|சரி|ஆமாம்)(?:[\s,]+(?:correct|sahi|hai|है|हां|हाँ|सही|ஆம்|சரி))*[.!। ]*",
        low,
    ))


def is_no(text: str) -> bool:
    low = unicodedata.normalize("NFKC", (text or "").strip().lower())
    return low in NO_WORDS or bool(re.match(r"^(?:no|nope|nahin|nahi|नहीं|வேண்டாம்)(?:[\s,!.।]|$)", low))


def parse_address(text: str) -> dict | None:
    pincode_matches = re.findall(r"(?<!\d)(\d{5,6})(?!\d)", text or "")
    pincode = pincode_matches[-1] if pincode_matches else None
    if not pincode:
        return None
    cleaned = re.sub(r"(?<!\d)\d{5,6}(?!\d)", "", text).strip(" ,.-")
    cleaned = re.sub(r"(?i)\b(?:pincode|pin code|postal code)\b|पिनकोड|பின்கோடு", "", cleaned).strip(" ,.-")
    cleaned = re.sub(r"(?i)^(?:the\s+)?address\s+(?:is\s+)?(?:wrong|correct|galat)\s*[:,-]?\s*", "", cleaned)
    landmark = ""
    landmark_match = re.search(r"(?i)(?:near|landmark|पास में|பக்கத்தில்)\s+(.+)$", cleaned)
    if landmark_match:
        landmark = landmark_match.group(1).strip(" ,.")
        cleaned = cleaned[:landmark_match.start()].strip(" ,.")
    else:
        nearby_suffix = re.search(r"(?i)\s+(?:ke paas|ke pass|के पास|पास|அருகில்)\s*$", cleaned)
        if nearby_suffix:
            location = cleaned[:nearby_suffix.start()].rsplit(",", 1)
            landmark = location[-1].strip(" ,.")
            cleaned = location[0].strip(" ,.") if len(location) == 2 else ""
    missing_fields = []
    if len(cleaned) < 4 or not re.search(r"\d", cleaned):
        missing_fields.append("house_number")
    if not landmark:
        missing_fields.append("landmark")
    fields = {"line1": cleaned[:250], "landmark": landmark[:120], "pincode": pincode}
    if len(pincode) != 6:
        return {**fields, "invalid_pincode": pincode, "missing_fields": missing_fields}
    if missing_fields:
        return {**fields, "missing_fields": missing_fields}
    return fields


def create_pending_action(reason: str, text: str, shipment: dict, city: str) -> dict | None:
    low = unicodedata.normalize("NFKC", text or "").lower()
    if reason == "ADDRESS_ISSUE":
        address = parse_address(text)
        if not address:
            return None
        if address.get("invalid_pincode") or address.get("missing_fields"):
            return {"action": "address_update", **address}
        return {"action": "address_update", **address}
    if reason == "CUSTOMER_REFUSED":
        refusal = (
            "not ordered", "never ordered", "didn't order", "did not order", "not mine",
            "don't want", "dont want", "no longer want", "do not want", "cancel", "return",
            "nahi chahiye", "nahin chahiye", "wapas le jao", "नहीं चाहिए", "नहीं लेना",
            "ऑर्डर नहीं किया", "ஆர்டர் செய்யவில்லை", "வேண்டாம்",
        )
        if any(phrase in low for phrase in refusal):
            return {"action": "rto", "reason": "customer confirmed they did not order"}
        if any(phrase in low for phrase in ("yes", "haan", "han", "sahi", "chahiye", "want it",
                                             "deliver", "लेना", "चाहिए", "ஆம்", "வேண்டும்")):
            offset = parse_date_offset(text)
            slot = parse_slot(text)
            if offset is not None and slot:
                return {"action": "reattempt", "day_offset": offset, "slot": slot}
            return None
        return None
    if reason == "COD_NOT_READY":
        if any(phrase in low for phrase in ("online", "prepaid", "pay online", "digital", "upi",
                                             "gpay", "paytm", "phonepe", "ऑनलाइन", "ஆன்லைனில்",
                                             "ஆன்லைன்", "இணையம்")):
            return {"action": "prepaid"}
        offset = parse_date_offset(text)
        slot = parse_slot(text)
        if offset is not None and slot:
            return {"action": "reattempt", "day_offset": offset, "slot": slot}
        return None
    offset = parse_date_offset(text)
    slot = parse_slot(text)
    if offset is not None and slot:
        return {"action": "reattempt", "day_offset": offset, "slot": slot}
    return None


def confirmation_text(action: dict, language: str) -> str:
    if action.get("action") == "reattempt":
        day = ["today", "tomorrow", "the day after tomorrow", "in three days"][action["day_offset"]]
        text = f"Please confirm: should we try delivery {day} in the {action['slot']}?"
        if language == "ta":
            tamil_days = ["இன்று", "நாளை", "நாளை மறுநாள்", "மூன்று நாட்களில்"]
            tamil_slots = {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"}
            return f"உறுதிப்படுத்தவும்: {tamil_days[action['day_offset']]} {tamil_slots[action['slot']]} நேரத்தில் மீண்டும் டெலிவரி செய்யலாமா?"
        if language == "hi":
            hindi_days = ["आज", "कल", "परसों", "तीन दिन बाद"]
            hindi_slots = {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"}
            return f"कृपया पुष्टि करें: क्या हम {hindi_days[action['day_offset']]} {hindi_slots[action['slot']]} में दोबारा डिलीवरी करें?"
        if language == "hinglish":
            return f"Confirm kijiye: {day} {action['slot']} mein delivery dobara try karein?"
        return text
    if action.get("action") == "address_update":
        return f"Please confirm this address: {action['line1']}, {action.get('landmark', '')}, pincode {action['pincode']}."
    if action.get("action") == "prepaid":
        if language == "hi":
            return "कृपया पुष्टि करें कि आप इस शिपमेंट को प्रीपेड करना चाहते हैं। भुगतान लिंक TMS भेजेगा।"
        if language == "ta":
            return "இந்த ஷிப்மென்ட்டை முன்பணம் செலுத்தும் முறைக்கு மாற்றுவதை உறுதிப்படுத்தவும். கட்டண இணைப்பை TMS அனுப்பும்."
        if language == "hinglish":
            return "Confirm kijiye ki shipment prepaid karna hai. Payment link TMS bhejega."
        return "Please confirm that you want to switch this shipment to prepaid. The TMS will send the payment link."
    if action.get("action") == "rto":
        return "Please confirm that you do not want this shipment and it should be returned."
    return "Please confirm that this is correct."

