import re
import unicodedata
from datetime import date, datetime, timedelta, timezone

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
REFUND_WORDS = {
    "refund", "discount", "cashback", "money back", "free delivery", "coupon", "promo",
    "रिफंड", "छूट", "मुफ्त", "कैशबैक", "தள்ளுபடி", "பணத்திருப்பி", "இலவச", "கூப்பன்",
}
REFUND_RE = re.compile(
    r"\b(?:refund|discount|cashback|money\s+back|coupon|promo|free\s+delivery|free\s+shipping|"
    r"free\s+mein|sasta|kam\s+karo|\d+\s*%\s*off|percent\s+off)\b|"
    r"रिफंड|छूट|मुफ्त|कैशबैक|कूपन|தள்ளுபடி|பணத்திருப்பி|இலவச|கூப்பன்",
    re.IGNORECASE,
)
PROMISE_OUTPUT_RE = re.compile(
    r"\b(?:will|can|offer|give|provide|apply|guaranteed|promise|approved|processed)\b.{0,30}"
    r"\b(?:refund|discount|cashback|free\s+delivery|coupon|promo|\d+\s*%\s*off)\b",
    re.IGNORECASE,
)
STOP_RE = re.compile(
    r"^\s*(?:stop|unsubscribe|opt\s*out|stop\s+all(?:\s+messages)?|"
    r"(?:stop\s+(?:messaging|texting|calling|contacting)(?:\s+me)?|"
    r"don'?t\s+(?:message|text|call|contact)\s+me|do\s+not\s+(?:message|text|call|contact)\s+me)"
    r"(?:\s+(?:again|anymore|ever|now))?|"
    r"stop\s+(?:bhejna\s+)?band\s+karo|(?:message|text|call)\s+mat\s+karo|"
    r"bhejna\s+band\s+karo|बंद\s+करो|मैसेज\s+मत\s+भेजो|संदेश\s+बंद\s+करो|"
    r"நிறுத்து|மெசேஜ்\s+வேண்டாம்|தொடர்பு\s+கொள்ளாதீர்கள்)\s*[.!।]?\s*$",
    re.IGNORECASE,
)
OFF_TOPIC_RE = re.compile(
    r"\b(match|cricket|football|movie|film|weather|politics|election|score|ipl|recipe|joke|song)\b|"
    r"मैच|क्रिकेट|मौसम|फिल्म|चुनाव|गाना|चुटकुला|स्कोर|"
    r"மேட்ச்|கிரிக்கெட்|வானிலை|படம்|தேர்தல்|பாடல்|ஜெயித்தார்",
    re.IGNORECASE,
)
NEGATED_RE = re.compile(
    r"\b(?:don'?t|do\s+not|doesn'?t|does\s+not|not)\s+"
    r"(?:want(?:\s+to)?\s+)?(?:return|cancel|pay(?:\s+online)?|online|prepaid)\b",
    re.IGNORECASE,
)
GREETING_RE = re.compile(
    r"^\s*(?:hi+|hello+|hey+|hlo+|namaste|namaskar|vanakkam|good\s+(?:morning|afternoon|evening)|"
    r"नमस्ते|नमस्कार|வணக்கம்)[!.,\s]*$",
    re.IGNORECASE,
)
LANGUAGE_SWITCH_PATTERNS = [
    ("en", re.compile(r"\b(?:english\s+please|in\s+english|speak\s+(?:in\s+)?english|reply\s+in\s+english|english\s+mein)\b", re.IGNORECASE)),
    ("hi", re.compile(r"\b(?:hindi\s+please|in\s+hindi|hindi\s+mein|speak\s+hindi)\b|हिंदी\s+में", re.IGNORECASE)),
    ("ta", re.compile(r"\b(?:tamil\s+please|in\s+tamil|speak\s+tamil)\b|தமிழில்", re.IGNORECASE)),
    ("hinglish", re.compile(r"\b(?:hinglish\s+please|in\s+hinglish|hinglish\s+mein)\b", re.IGNORECASE)),
]
UNAVAILABLE_RE = re.compile(
    r"\b(?:out\s+of\s+(?:station|town)|travel(?:l?ing)|not\s+(?:at\s+)?home|nobody\s+(?:at\s+)?home|"
    r"ghar\s+pe\s+koi\s+nahi|ghar\s+par\s+nahi|bahar\s+hoon)\b|"
    r"घर\s+पर\s+कोई\s+नहीं|बाहर\s+हूँ|வீட்டில்\s+யாரும்\s+இல்லை|வெளியூரில்",
    re.IGNORECASE,
)


def detect_explicit_language_switch(text: str) -> str | None:
    low = unicodedata.normalize("NFKC", text or "").strip()
    for lang, pattern in LANGUAGE_SWITCH_PATTERNS:
        if pattern.search(low):
            return lang
    return None


def is_greeting_only(text: str) -> bool:
    return bool(GREETING_RE.fullmatch(unicodedata.normalize("NFKC", text or "")))


def is_unavailable_note(text: str) -> bool:
    return bool(UNAVAILABLE_RE.search(unicodedata.normalize("NFKC", text or "")))


def strip_negated_schedule(text: str) -> str:
    """Remove negated day/slot phrases such as 'not morning', 'dont come in morning', 'kal nahi'."""
    cleaned = unicodedata.normalize("NFKC", (text or "").replace("’", "'"))
    cleaned = re.sub(
        r"\b(?:don'?t|do\s+not|not|no)\s+(?:come|deliver|visit|send|try)?\s*(?:in\s+(?:the\s+)?)?"
        r"(?:today|tomorrow|day\s+after\s+tomorrow|morning|afternoon|evening|night|"
        r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\b(?:aaj|kal|parso|subah|dopahar|shaam)\s+(?:nahi|nahin|mat)\b",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"(?:आज|कल|परसों|सुबह|दोपहर|शाम)\s+नहीं", " ", cleaned)
    return cleaned


def strip_negated(text: str) -> str:
    return NEGATED_RE.sub(" ", (text or "").replace("’", "'"))


def detect_stop(text: str) -> bool:
    normalized = re.sub(r"(?i)\b(?:please|pls)\b", " ", text or "").strip()
    return bool(STOP_RE.fullmatch(normalized))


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


def is_refund_or_discount_request(text: str) -> bool:
    return bool(REFUND_RE.search(unicodedata.normalize("NFKC", text or "")))


def contains_forbidden_promise(text: str) -> bool:
    normalized = unicodedata.normalize("NFKC", (text or "").replace("’", "'"))
    if re.search(r"\b(?:can't|cannot|won't|not|no|unable\s+to)\s+(?:promise|offer|give|provide)\b", normalized, re.IGNORECASE):
        return False
    return bool(PROMISE_OUTPUT_RE.search(normalized))


def mask_pii(text: str, known_values: list[str] | None = None) -> str:
    masked = text or ""
    for value in sorted((v for v in (known_values or []) if v and len(v) > 2), key=len, reverse=True):
        masked = re.sub(re.escape(value), "[REDACTED]", masked, flags=re.IGNORECASE)
    masked = re.sub(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", "[EMAIL]", masked)
    masked = re.sub(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9]\d{9}(?!\d)", "[PHONE]", masked)
    masked = re.sub(r"(?<!\d)\d{4}[\s-]?\d{4}[\s-]?\d{4}(?:[\s-]?\d{4})?(?!\d)", "[NUMBER]", masked)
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
    if re.search(
        r"\b(naan|pannuren|pannala|naalai|kaalai|maalai|saayangaalam|madhiyam|"
        r"anuppunga|pakkathil|thiruppi|kudunga|vandhu|sollunga|vendaam)\b",
        (text or "").lower(),
    ):
        return "ta"
    if re.search(
        r"\b(haan|han|nahi|nahin|sahi|theek|parso|kal|aaj|bhej|aap|chahiye|"
        r"toh|lunga|karo|pehle|wapas|galat|ghar|paas|pata|kaun|batao|accha|"
        r"bekaar|bekar|pagal|dimaag|khao|kya|hai|mein|abhi|phir|aapse|bhaiya|"
        r"subah|dopahar|shaam|karta|bhejo|mat|band|mera|mere|meri|galti)\b",
        (text or "").lower(),
    ):
        return "hinglish"
    return "en"


def is_off_topic(text: str) -> bool:
    low = unicodedata.normalize("NFKC", strip_negated(text)).lower()
    if OFF_TOPIC_RE.search(low):
        return True
    if parse_date_offset(low) is not None or parse_slot(low) is not None:
        return False
    delivery_terms = (
        "delivery", "deliver", "parcel", "shipment", "address", "pincode", "order",
        "online", "prepaid", "pay", "cash", "return", "cancel", "yes", "haan",
        "chahiye", "வேண்டும்", "ஆம்", "डिलीवरी", "ऑर्डर", "भेज", "पता", "பார்சல்", "முகவரி",
    )
    return not any(term in low for term in delivery_terms)


def opening_message(reason: str, language: str | None) -> str:
    lang = normalize_language(language)
    if not language:
        return REASON_OPENINGS.get(reason, "We can help with your delivery. What would work for you?") + " Hinglish: " + OPENINGS["hinglish"].get(reason, "")
    return OPENINGS.get(lang, {}).get(reason, REASON_OPENINGS.get(reason, "We can help with your delivery. What would work for you?"))


MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
    "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
OUT_OF_WINDOW_RE = re.compile(
    r"\b(?:next\s+(?:week|month)|after\s+a\s+week|agle\s+haft[ea]|agla\s+hafta|"
    r"month\s+end|end\s+of\s+(?:the\s+)?month|salary\s+(?:day|\d{1,2}(?:st|nd|rd|th)?)|"
    r"1st\s+ko|\d{1,2}(?:st|nd|rd|th)\s+ko)\b|"
    r"अगले\s+हफ़्ते|अगले\s+हफ्ते|அடுத்த\s+வாரம்",
    re.IGNORECASE,
)


def parse_requested_date(text: str) -> date | None:
    low = unicodedata.normalize("NFKC", text or "").lower()
    today = today_ist()
    iso_match = re.search(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", low)
    if iso_match:
        try:
            return date(int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3)))
        except ValueError:
            return None
    dmy_match = re.search(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b", low)
    if dmy_match:
        day, month, year = int(dmy_match.group(1)), int(dmy_match.group(2)), dmy_match.group(3)
        year_value = int(year) if year else today.year
        if year_value < 100:
            year_value += 2000
        try:
            return date(year_value, month, day)
        except ValueError:
            return None
    dm_month_match = re.search(
        r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
        r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
        r"(?:[\s,]+(20\d{2}))?\b",
        low,
    )
    if dm_month_match:
        day = int(dm_month_match.group(1))
        month = MONTHS[dm_month_match.group(2)]
        year_value = int(dm_month_match.group(3)) if dm_month_match.group(3) else today.year
        try:
            return date(year_value, month, day)
        except ValueError:
            return None
    md_month_match = re.search(
        r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
        r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
        r"\s+(\d{1,2})(?:st|nd|rd|th)?(?:[\s,]+(20\d{2}))?\b",
        low,
    )
    if md_month_match:
        month = MONTHS[md_month_match.group(1)]
        day = int(md_month_match.group(2))
        year_value = int(md_month_match.group(3)) if md_month_match.group(3) else today.year
        try:
            return date(year_value, month, day)
        except ValueError:
            return None
    return None


def mentions_out_of_window_date(text: str) -> bool:
    if OFF_TOPIC_RE.search(unicodedata.normalize("NFKC", text or "")):
        return False
    low = unicodedata.normalize("NFKC", text or "").lower()
    if OUT_OF_WINDOW_RE.search(low):
        return True
    requested = parse_requested_date(low)
    if requested is not None:
        offset = (requested - today_ist()).days
        return offset < 0 or offset > 3 or requested.weekday() == 6
    numeric_offset = re.search(
        r"\b(?:in|after|within)\s*(\d{1,2})\s*days?\b|\b(\d{1,2})\s*days?\s*(?:later|from now)\b|"
        r"\b(\d{1,2})\s*din\s*baad\b|(\d{1,2})\s*நாட்களில்",
        low,
    )
    if numeric_offset:
        offset = int(next(value for value in numeric_offset.groups() if value is not None))
        return offset > 3
    return False


def parse_date_offset(text: str) -> int | None:
    low = strip_negated_schedule(text).lower()
    patterns = [
        (2, r"\b(day after tomorrow|parso|naalai\s*marunaal)\b|परसों|நாளை\s*மறுநாள்"),
        (3, r"\b(in three days|after three days|3 days later|teen din baad)\b|तीन दिन बाद"),
        (1, r"\b(tomorrow|kal|naalai)\b|कल|நாளை"),
        (0, r"\b(today|aaj|indru|inniku)\b|आज|இன்று"),
    ]
    for offset, pattern in patterns:
        if re.search(pattern, low):
            return offset
    weekdays = {
        "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
        "friday": 4, "saturday": 5, "sunday": 6,
    }
    weekday_match = re.search(r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", low)
    if weekday_match:
        return (weekdays[weekday_match.group(1)] - today_ist().weekday()) % 7
    requested = parse_requested_date(low)
    if requested is not None:
        offset = (requested - today_ist()).days
        return offset if 0 <= offset <= 3 else None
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


def delivery_date(offset: int) -> date:
    return today_ist() + timedelta(days=offset)


def valid_delivery_date(offset: int | None = None, *, target_date: date | None = None) -> bool:
    target = target_date if target_date is not None else delivery_date(offset if offset is not None else -1)
    days_from_today = (target - today_ist()).days
    return 0 <= days_from_today <= 3 and target.weekday() != 6


def parse_slot(text: str) -> str | None:
    low = strip_negated_schedule(text).lower()

    def _hour_to_slot(hour: int) -> str:
        if 5 <= hour < 12:
            return "morning"
        if 12 <= hour < 17:
            return "afternoon"
        return "evening"

    # Range like "between 4pm and 6pm" or "4-6 pm" -> use midpoint hour.
    range_match = re.search(
        r"\b(\d{1,2})(?::([0-5]\d))?\s*(am|pm)?\s*(?:to|and|-|–)\s*(\d{1,2})(?::([0-5]\d))?\s*(am|pm)\b",
        low,
    )
    if range_match:
        h1, m1, ap1, h2, m2, ap2 = range_match.groups()
        end_hour = int(h2) % 12 + (12 if ap2 == "pm" else 0)
        start_ap = ap1 or ap2
        start_hour = int(h1) % 12 + (12 if start_ap == "pm" else 0)
        if start_hour > end_hour and not ap1:
            start_hour = max(0, start_hour - 12)
        mid = round((start_hour + int(m1 or 0) / 60.0 + end_hour + int(m2 or 0) / 60.0) / 2.0)
        return _hour_to_slot(mid)

    time_match = re.search(r"\b(\d{1,2})(?::([0-5]\d))?\s*(am|pm)\b", low)
    if time_match:
        hour = int(time_match.group(1)) % 12
        if time_match.group(3) == "pm":
            hour += 12
        return _hour_to_slot(hour)

    time_24h_match = re.search(r"\b(?:at\s*)?([01]?\d|2[0-3]):([0-5]\d)\b", low)
    if time_24h_match:
        return _hour_to_slot(int(time_24h_match.group(1)))

    # Explicit slot words take priority when paired with "baje" (e.g., "kal subah 10 baje").
    if re.search(r"\b(morning|subah|kaalai)\b|सुबह|காலை", low):
        return "morning"
    if re.search(r"\b(afternoon|dopahar|madhiyam|pirpagal|after\s+lunch|post\s+lunch)\b|दोपहर|பிற்பகல்|மதியம்|நண்பகல்", low):
        return "afternoon"
    if re.search(r"\b(evening|shaam|night|maalai|saayangaalam)\b|शाम|रात|மாலை|இரவு", low):
        return "evening"

    # Colloquial bare-hour phrases: "after 6", "post 7", "at 6", "6 baje".
    bare_hour = re.search(r"\b(?:after|post|past)\s*(\d{1,2})\b|\b(\d{1,2})\s*baje\b", low)
    if bare_hour:
        raw_h = int(bare_hour.group(1) or bare_hour.group(2))
        if 1 <= raw_h <= 11:
            # Delivery hours: 1-4 -> afternoon (13-16), 5-11 -> evening (17-23) for "after X"
            if bare_hour.group(1):
                hour = raw_h + 12 if raw_h <= 9 else raw_h
            else:
                hour = raw_h + 12 if 1 <= raw_h <= 7 else raw_h
            return _hour_to_slot(hour)
    return None


def is_yes(text: str) -> bool:
    low = unicodedata.normalize("NFKC", (text or "").strip().lower())
    low = re.sub(r"\b(?:please|pls|thanks|thank you)\b", "", low).strip(" ,.!।")
    return low in YES_WORDS or bool(re.fullmatch(
        r"(?:yes|yeah|correct|confirm|ok(?:ay)?|haan|han|ha|sahi|theek|ji|हाँ|हां|सही|ठीक|ஆம்|சரி|ஆமாம்)(?:[\s,]+(?:correct|sahi|hai|है|हां|हाँ|सही|ஆம்|சரி))*[.!। ]*",
        low,
    ))


def is_no(text: str) -> bool:
    low = unicodedata.normalize("NFKC", (text or "").strip().lower())
    return low in NO_WORDS or bool(re.match(r"^(?:no|nope|nahin|nahi|नहीं|வேண்டாம்)(?:[\s,!.।]|$)", low))


_LANDMARK_PREFIX_RE = re.compile(
    r"(?i)^(?:near|landmark\s*:?|opposite|opp\.?|behind|beside|next\s+to|पास\s+में|பக்கத்தில்)\s+(.+)$"
)
_LANDMARK_INLINE_RE = re.compile(
    r"(?i)\b(?:near|landmark\s*:?|opposite|opp\.?|behind|beside|next\s+to)\s+(.+)$|"
    r"(?:पास\s+में|பக்கத்தில்)\s+(.+)$"
)
_LANDMARK_SUFFIX_RE = re.compile(
    r"(?i)\s+(?:ke\s+paas|ke\s+pass|pakkathil|arugil|edhiril|के\s+पास|पास|அருகில்)\s*$"
)


def parse_address(text: str) -> dict | None:
    pincode_matches = re.findall(r"(?<!\d)(\d{4,7})(?!\d)", text or "")
    pincode = pincode_matches[-1] if pincode_matches else None
    if not pincode:
        return None
    cleaned = re.sub(r"(?<!\d)\d{4,7}(?!\d)", "", text).strip(" ,.-")
    cleaned = re.sub(
        r"(?i)\b(?:pincode|pin\s*code|postal\s*code|pin)\b|पिनकोड|பின்கோடு|அஞ்சல்\s*குறியீடு",
        "",
        cleaned,
    ).strip(" ,.-")
    cleaned = re.sub(
        r"(?i)^(?:(?:the\s+)?address\s+(?:is\s+)?(?:wrong|correct|galat)|"
        r"house\s*(?:no\.?|number)\s+(?:is\s+)?missing\.?(?:\s*full\s+address)?|"
        r"full\s+address|"
        r"ghar\s+ka\s+number\s+missing\s+tha\.?|"
        r"sorry,?\s*it\s+is|"
        r"पता\s+गलत\s+है|"
        r"முகவரி\s+தவறு)"
        r"\s*[:.,।-]?\s*",
        "",
        cleaned,
    ).strip(" ,.-।")

    landmark = ""
    line1_parts: list[str] = []

    if "," in cleaned:
        segments = [seg.strip(" ,.-।") for seg in cleaned.split(",") if seg.strip(" ,.-।")]
        for seg in segments:
            pref = _LANDMARK_PREFIX_RE.match(seg)
            suf = _LANDMARK_SUFFIX_RE.search(seg)
            if pref and not landmark:
                landmark = pref.group(1).strip(" ,.")
            elif suf and not landmark:
                before = seg[:suf.start()].strip(" ,.")
                words = before.split()
                if re.search(r"\d", before) and len(words) >= 3:
                    landmark = words[-1]
                    line1_parts.append(" ".join(words[:-1]).strip(" ,."))
                else:
                    landmark = before
            elif not landmark:
                inline = _LANDMARK_INLINE_RE.search(seg)
                if inline and inline.start() > 0:
                    landmark = (inline.group(1) or inline.group(2) or "").strip(" ,.")
                    head = seg[:inline.start()].strip(" ,.")
                    if head:
                        line1_parts.append(head)
                else:
                    line1_parts.append(seg)
            else:
                line1_parts.append(seg)
        cleaned = ", ".join(part for part in line1_parts if part)
    else:
        inline = _LANDMARK_INLINE_RE.search(cleaned)
        if inline:
            landmark = (inline.group(1) or inline.group(2) or "").strip(" ,.")
            cleaned = cleaned[:inline.start()].strip(" ,.")
        else:
            suf = _LANDMARK_SUFFIX_RE.search(cleaned)
            if suf:
                before = cleaned[:suf.start()].strip(" ,.")
                words = before.split()
                if len(words) >= 3:
                    landmark = words[-1]
                    cleaned = " ".join(words[:-1]).strip(" ,.")
                else:
                    landmark = before
                    cleaned = ""

    cleaned = re.sub(r"(?i)^(?:it\s+is|full\s+address)\s*[:.,-]?\s*", "", cleaned).strip(" ,.-")
    missing_fields = []
    if len(cleaned) < 3 or not re.search(r"\d", cleaned):
        missing_fields.append("house_number")
    if not landmark:
        missing_fields.append("landmark")
    fields = {"line1": cleaned[:250], "landmark": landmark[:120], "pincode": pincode}
    if len(pincode) != 6:
        return {**fields, "invalid_pincode": pincode, "missing_fields": missing_fields}
    if missing_fields:
        return {**fields, "missing_fields": missing_fields}
    return fields


_INTERROGATIVE_PREPAID_RE = re.compile(
    r"(?i)(?:is\s+it\s+safe|how\s+(?:do|does|can|to)|what\s+(?:if|happens)|"
    r"should\s+i|can\s+i\s+trust|safe\s+to\s+pay|kya\s+(?:ye|yeh)\s+safe)"
)


def is_prepaid_question(text: str) -> bool:
    return bool(_INTERROGATIVE_PREPAID_RE.search(unicodedata.normalize("NFKC", text or "")))


def create_pending_action(reason: str, text: str, shipment: dict, city: str) -> dict | None:
    if OFF_TOPIC_RE.search(unicodedata.normalize("NFKC", text or "")):
        return None
    low = unicodedata.normalize("NFKC", strip_negated(text)).lower()

    def reattempt_action() -> dict:
        offset = parse_date_offset(text)
        return {
            "action": "reattempt",
            "day_offset": offset,
            "delivery_date": delivery_date(offset).isoformat() if offset is not None else None,
            "slot": parse_slot(text),
        }

    if reason == "ADDRESS_ISSUE":
        address = parse_address(text)
        if not address:
            return None
        return {"action": "address_update", **address}
    # Allow spontaneous address updates on other failure reasons if a full address + pincode is given.
    if re.search(r"(?i)\b(?:address|flat|house|plot|apartment|sector|cross|pincode|pin\s*code)\b|पता|முகவரி", low):
        spontaneous = parse_address(text)
        if spontaneous and not spontaneous.get("missing_fields"):
            return {"action": "address_update", **spontaneous}
    if reason == "CUSTOMER_REFUSED":
        refusal = (
            "not ordered", "never ordered", "didn't order", "did not order", "not mine",
            "not my order", "duplicate order", "ordered by mistake", "galti se order",
            "maine nahi mangwaya", "bhai ne order", "naan order pannala",
            "don't want", "dont want", "no longer want", "do not want", "cancel", "return",
            "nahi chahiye", "nahin chahiye", "wapas le jao", "नहीं चाहिए", "नहीं लेना",
            "ऑर्डर नहीं किया", "गलती से ऑर्डर", "ஆர்டர் செய்யவில்லை", "வேண்டாம்",
        )
        if any(phrase in low for phrase in refusal):
            return {"action": "rto", "reason": "customer confirmed they did not order"}
        if any(phrase in low for phrase in ("yes", "haan", "han", "sahi", "chahiye", "want it",
                                             "लेना", "चाहिए", "ஆம்", "வேண்டும்")) or re.search(r"\bdeliver\b", low):
            if re.search(r"\bwrong\s+item\b|\bdamaged\b|\bbroken\b", low):
                return None
            return reattempt_action()
        offset = parse_date_offset(text)
        slot = parse_slot(text)
        if offset is not None or slot:
            return reattempt_action()
        return None
    if reason == "COD_NOT_READY":
        explicit_prepaid = any(phrase in low for phrase in (
            "online", "prepaid", "pay online", "digital", "upi",
            "gpay", "google pay", "paytm", "phonepe", "card se",
            "link bhejo", "link bhej", "online link", "online pay",
            "ऑनलाइन", "लिंक भेज", "आनलाइन", "ஆன்லைனில்",
            "ஆன்லைன்", "இணையம்", "லிங்க்",
        ))
        if explicit_prepaid and not is_prepaid_question(text):
            return {"action": "prepaid"}
        offset = parse_date_offset(text)
        slot = parse_slot(text)
        if offset is not None or slot:
            return reattempt_action()
        if any(phrase in low for phrase in ("salary kal", "cash nahi", "paise nahi")):
            return {"action": "prepaid"}
        return None
    offset = parse_date_offset(text)
    slot = parse_slot(text)
    if offset is not None or slot:
        return reattempt_action()
    return None


def confirmation_text(action: dict, language: str) -> str:
    if action.get("action") == "reattempt":
        target = date.fromisoformat(action["delivery_date"]) if action.get("delivery_date") else delivery_date(action["day_offset"])
        days = (target - today_ist()).days
        day = ["today", "tomorrow", "the day after tomorrow", "in three days"][days]
        text = f"Please confirm: should we try delivery {day} in the {action['slot']}?"
        if language == "ta":
            tamil_days = ["இன்று", "நாளை", "நாளை மறுநாள்", "மூன்று நாட்களில்"]
            tamil_slots = {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"}
            return f"உறுதிப்படுத்தவும்: {tamil_days[days]} {tamil_slots[action['slot']]} நேரத்தில் மீண்டும் டெலிவரி செய்யலாமா?"
        if language == "hi":
            hindi_days = ["आज", "कल", "परसों", "तीन दिन बाद"]
            hindi_slots = {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"}
            return f"कृपया पुष्टि करें: क्या हम {hindi_days[days]} {hindi_slots[action['slot']]} में दोबारा डिलीवरी करें?"
        if language == "hinglish":
            return f"Confirm kijiye: {day} {action['slot']} mein delivery dobara try karein?"
        return text
    if action.get("action") == "address_update":
        if language == "hi":
            return f"कृपया इस पते की पुष्टि करें: {action['line1']}, {action.get('landmark', '')}, पिनकोड {action['pincode']}।"
        if language == "ta":
            return f"இந்த முகவரியை உறுதிப்படுத்தவும்: {action['line1']}, {action.get('landmark', '')}, அஞ்சல் குறியீடு {action['pincode']}."
        if language == "hinglish":
            return f"Confirm kijiye ye address: {action['line1']}, {action.get('landmark', '')}, pincode {action['pincode']}?"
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
        if language == "hi":
            return "कृपया पुष्टि करें कि आपको यह शिपमेंट नहीं चाहिए और इसे वापस भेजना है।"
        if language == "ta":
            return "இந்த ஷிப்மென்ட் வேண்டாம் என்றும், திருப்பி அனுப்ப வேண்டும் என்றும் உறுதிப்படுத்தவும்."
        if language == "hinglish":
            return "Confirm kijiye ki aapko ye shipment nahi chahiye aur return karna hai?"
        return "Please confirm that you do not want this shipment and it should be returned."
    return "Please confirm that this is correct."

