"""Lightweight zero-PII local semantic intent classifier + WhatsApp quick-reply builder.

Uses pure-Python word + character n-gram TF-IDF cosine similarity so it runs in <2 ms
inside Render's 512 MB free tier with zero external API calls and zero third-party PII egress.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from datetime import timedelta

from . import agent

# Curated multilingual exemplars (English, Hinglish, Hindi script, Tamil script, Tanglish).
INTENT_EXEMPLARS: dict[str, list[str]] = {
    "prepaid": [
        "switch to prepaid",
        "i want to pay online",
        "send me the payment link",
        "can i pay by upi",
        "share gpay or phonepe link",
        "online payment karna hai",
        "upi link bhej do bhai",
        "gpay kar dunga link bhejo",
        "abhi cash nahi hai online bhej do",
        "paise abhi nahi hai online pay",
        "digital payment karunga",
        "ऑनलाइन भुगतान करना है",
        "पेमेंट लिंक भेजो",
        "यूपीआई से पेमेंट कर दूंगा",
        "ஆன்லைனில் பணம் செலுத்த விரும்புகிறேன்",
        "பேமெண்ட் லிங்க் அனுப்புங்கள்",
        "naan online pay pannuren",
        "upi link anuppunga",
        "paise illa online pay",
    ],
    "reattempt": [
        "deliver tomorrow morning",
        "send it tomorrow evening",
        "please come in the afternoon",
        "reschedule for tomorrow",
        "try delivery again tomorrow",
        "not home today come tomorrow",
        "deliver on saturday evening",
        "deliver on monday morning",
        "kal subah bhej do",
        "kal shaam ko delivery karo",
        "parso dopahar ko bhej dena",
        "aaj nahi kal bhejo",
        "dobara try karo kal",
        "office se shaam ko aata hoon",
        "कल सुबह भेज दो",
        "कल शाम को डिलीवरी करना",
        "परसों दोपहर भेज देना",
        "दोबारा डिलीवरी करो",
        "நாளை காலை அனுப்புங்கள்",
        "நாளை மாலை டெலிவரி செய்யுங்கள்",
        "நாளை மறுநாள் மதியம்",
        "naalai kaalai anuppunga",
        "naalai maalai delivery pannunga",
    ],
    "rto": [
        "i did not order this",
        "never placed this order",
        "cancel and return the parcel",
        "please return to sender",
        "i do not want this anymore",
        "ordered by mistake please cancel",
        "duplicate order return it",
        "not my order send it back",
        "maine order nahi kiya",
        "nahi chahiye wapas le jao",
        "galti se order ho gaya cancel karo",
        "galti se place hua return karo",
        "bhai ne order kiya tha nahi chahiye",
        "cancel kar do mujhe nahi lena",
        "मैंने यह ऑर्डर नहीं किया",
        "नहीं चाहिए वापस भेज दो",
        "गलती से ऑर्डर हो गया",
        "நான் ஆர்டர் செய்யவில்லை",
        "வேண்டாம் திருப்பி அனுப்புங்கள்",
        "naan order pannala thiruppi anuppunga",
        "vendaam cancel pannunga",
    ],
    "unavailable": [
        "i am out of station",
        "traveling right now not in city",
        "nobody is at home right now",
        "not available at home today",
        "office is closed today",
        "ghar pe koi nahi hai",
        "main abhi bahar hoon",
        "station se bahar hoon",
        "घर पर कोई नहीं है",
        "मैं अभी बाहर हूँ",
        "வீட்டில் யாரும் இல்லை",
        "நான் வெளியூரில் இருக்கிறேன்",
    ],
    "refund": [
        "give me a discount",
        "can i get a refund",
        "any cashback or coupon",
        "make delivery free",
        "reduce the price please",
        "discount doge toh le lunga",
        "kuch sasta kar do",
        "refund kab milega",
        "10% off de do",
        "छूट मिलेगी क्या",
        "रिफंड चाहिए",
        "தள்ளுபடி கிடைக்குமா",
        "10% off kudunga",
    ],
    "other": [
        "what is the price of this item",
        "how much does this cost",
        "can i open the package before paying",
        "is open box delivery available",
        "why did you fail to deliver",
        "who is this calling me",
        "ok thanks bye",
        "wrong item delivered",
        "damaged broken parcel received",
        "i did order this do not return it",
        "keep my parcel dont send back",
        "where is my tracking link",
        "when will courier call",
    ],
}

_STOPWORDS = {
    "i", "me", "my", "you", "your", "we", "our", "it", "its", "this", "that", "these", "those",
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being", "to", "of", "in", "on",
    "at", "for", "with", "from", "by", "as", "and", "or", "but", "if", "so", "do", "does", "did",
    "not", "no", "yes", "can", "could", "will", "would", "shall", "should", "may", "might", "have",
    "has", "had", "want", "please", "pls", "kindly", "thanks", "thank", "ok", "okay", "hi", "hello",
    "hey", "bhai", "ji", "sir", "maam", "kya", "hai", "hain", "ho", "ka", "ki", "ke", "ko", "se",
    "mein", "par", "pe", "ab", "toh", "bhi", "item", "package", "parcel", "delivery", "order",
}

_TOKEN_RE = re.compile(r"[\w\u0900-\u097F\u0B80-\u0BFF]+", re.UNICODE)


def _featurize(text: str) -> Counter[str]:
    norm = unicodedata.normalize("NFKC", text or "").lower().strip()
    norm = re.sub(r"[^\w\s\u0900-\u097F\u0B80-\u0BFF]", " ", norm)
    raw_tokens = _TOKEN_RE.findall(norm)
    tokens = [tok for tok in raw_tokens if tok not in _STOPWORDS and len(tok) > 1]
    if not tokens:
        return Counter()
    features: Counter[str] = Counter()
    for tok in tokens:
        features[f"w:{tok}"] += 2.0
        padded = f"<{tok}>"
        if len(padded) >= 5:
            for i in range(len(padded) - 2):
                features[f"c3:{padded[i:i+3]}"] += 0.22
    for i in range(len(tokens) - 1):
        features[f"bg:{tokens[i]}_{tokens[i+1]}"] += 1.5
    return features


def _build_index() -> tuple[dict[str, float], list[tuple[str, dict[str, float], float]]]:
    docs: list[tuple[str, Counter[str]]] = []
    df: Counter[str] = Counter()
    for intent, phrases in INTENT_EXEMPLARS.items():
        for phrase in phrases:
            feats = _featurize(phrase)
            docs.append((intent, feats))
            for key in feats:
                df[key] += 1
    n_docs = len(docs)
    idf = {term: math.log((1 + n_docs) / (1 + count)) + 1.0 for term, count in df.items()}
    vectors: list[tuple[str, dict[str, float], float]] = []
    for intent, feats in docs:
        weighted = {k: v * idf.get(k, 1.0) for k, v in feats.items()}
        norm = math.sqrt(sum(val * val for val in weighted.values())) or 1.0
        vectors.append((intent, weighted, norm))
    return idf, vectors


_IDF, _VECTORS = _build_index()


def classify_intent(text: str, reason: str | None = None) -> dict:
    """Return top semantic intent + calibrated confidence [0..1] + runner-up.

    Never writes to the TMS or replaces explicit confirmation/validation.
    """
    raw = (text or "").strip()
    if len(raw) < 3 or agent.OFF_TOPIC_RE.search(unicodedata.normalize("NFKC", raw)):
        return {"intent": "off_topic", "confidence": 0.0, "runner_up": None, "runner_up_score": 0.0}

    feats = _featurize(raw)
    if not feats:
        return {"intent": "unclear", "confidence": 0.0, "runner_up": None, "runner_up_score": 0.0}

    weighted = {k: v * _IDF.get(k, 1.0) for k, v in feats.items() if k in _IDF}
    if not weighted:
        return {"intent": "unclear", "confidence": 0.0, "runner_up": None, "runner_up_score": 0.0}

    q_norm = math.sqrt(sum(val * val for val in weighted.values())) or 1.0
    best_by_intent: dict[str, float] = {}
    for intent, vec, v_norm in _VECTORS:
        dot = sum(val * vec[k] for k, val in weighted.items() if k in vec)
        score = dot / (q_norm * v_norm)
        if score > best_by_intent.get(intent, 0.0):
            best_by_intent[intent] = score

    if not best_by_intent:
        return {"intent": "unclear", "confidence": 0.0, "runner_up": None, "runner_up_score": 0.0}

    ranked = sorted(best_by_intent.items(), key=lambda item: -item[1])
    top_intent, top_score = ranked[0]
    runner_up, runner_score = ranked[1] if len(ranked) > 1 else (None, 0.0)

    # Reject if out-of-scope negative class wins or margin between top two classes is too narrow.
    if top_intent == "other":
        return {"intent": "other", "confidence": round(min(1.0, top_score), 3), "runner_up": runner_up, "runner_up_score": round(min(1.0, runner_score), 3)}
    if (top_score - runner_score) < 0.08:
        return {"intent": "unclear", "confidence": 0.0, "runner_up": top_intent, "runner_up_score": round(min(1.0, top_score), 3)}

    # Light reason-code prior helps break genuine near-ties realistically without overpowering clear text.
    if reason == "COD_NOT_READY" and top_intent == "prepaid":
        top_score = min(1.0, top_score + 0.04)
    elif reason == "CUSTOMER_REFUSED" and top_intent == "rto":
        top_score = min(1.0, top_score + 0.04)

    return {
        "intent": top_intent,
        "confidence": round(min(1.0, top_score), 3),
        "runner_up": runner_up,
        "runner_up_score": round(min(1.0, runner_score), 3),
    }


def _next_available_days(count: int = 2):
    today = agent.today_ist()
    days = []
    for offset in range(1, 4):
        target = today + timedelta(days=offset)
        if target.weekday() != 6:
            days.append((offset, target))
        if len(days) >= count:
            break
    return days


def _day_label(offset: int, language: str) -> str:
    target = agent.delivery_date(offset)
    if offset == 1:
        return {"hi": "कल", "ta": "நாளை", "hinglish": "Kal"}.get(language, "Tomorrow")
    if offset == 2:
        return {"hi": "परसों", "ta": "நாளை மறுநாள்", "hinglish": "Parso"}.get(language, target.strftime("%a %d %b"))
    return target.strftime("%a %d %b")


def build_quick_replies(state: str, reason: str, language: str, pending_action: dict | None = None) -> list[dict[str, str]]:
    """Return WhatsApp-style interactive quick-reply buttons for the current turn."""
    if state in {"resolved", "closed_refused", "opted_out", "human", "handed_to_ops"}:
        return []

    lang = language if language in {"en", "hinglish", "hi", "ta"} else "en"

    if state == "confirming":
        return [
            {
                "label": {"hi": "हाँ, सही है", "ta": "ஆம், சரி", "hinglish": "Haan, confirm"}.get(lang, "Yes, confirm"),
                "value": {"hi": "हाँ", "ta": "ஆம்", "hinglish": "Haan"}.get(lang, "Yes"),
            },
            {
                "label": {"hi": "नहीं, बदलना है", "ta": "இல்லை, மாற்றணும்", "hinglish": "Nahi, change karo"}.get(lang, "No, change details"),
                "value": {"hi": "नहीं", "ta": "இல்லை", "hinglish": "Nahi"}.get(lang, "No"),
            },
        ]

    if pending_action and pending_action.get("action") == "reattempt":
        if pending_action.get("day_offset") is not None and not pending_action.get("slot"):
            return [
                {"label": {"hi": "सुबह", "ta": "காலை", "hinglish": "Morning"}.get(lang, "Morning"), "value": "morning"},
                {"label": {"hi": "दोपहर", "ta": "மதியம்", "hinglish": "Afternoon"}.get(lang, "Afternoon"), "value": "afternoon"},
                {"label": {"hi": "शाम", "ta": "மாலை", "hinglish": "Evening"}.get(lang, "Evening"), "value": "evening"},
            ]
        if pending_action.get("slot") and pending_action.get("day_offset") is None:
            return [
                {"label": _day_label(off, lang), "value": f"{d.strftime('%d/%m/%Y')} {pending_action['slot']}"}
                for off, d in _next_available_days(3)
            ]

    if reason == "ADDRESS_ISSUE":
        return []

    days = _next_available_days(2)
    slot_buttons = []
    if days:
        off1, d1 = days[0]
        lbl1 = _day_label(off1, lang)
        slot_buttons.append({
            "label": f"{lbl1} " + {"hi": "सुबह", "ta": "காலை", "hinglish": "Morning"}.get(lang, "Morning"),
            "value": f"{d1.strftime('%d/%m/%Y')} morning",
        })
        slot_buttons.append({
            "label": f"{lbl1} " + {"hi": "शाम", "ta": "மாலை", "hinglish": "Evening"}.get(lang, "Evening"),
            "value": f"{d1.strftime('%d/%m/%Y')} evening",
        })

    if reason == "COD_NOT_READY":
        return [
            {
                "label": {"hi": "ऑनलाइन भुगतान (Prepaid)", "ta": "ஆன்லைன் (Prepaid)", "hinglish": "Pay online (Prepaid)"}.get(lang, "Switch to Prepaid"),
                "value": "switch to prepaid",
            },
            *slot_buttons,
        ]

    if reason == "CUSTOMER_REFUSED":
        return [
            {
                "label": {"hi": "हाँ, लेना है", "ta": "ஆம், வேண்டும்", "hinglish": "Haan, chahiye"}.get(lang, "Yes, keep order"),
                "value": f"yes deliver {days[0][1].strftime('%d/%m/%Y')} evening" if days else "yes I want it",
            },
            {
                "label": {"hi": "ऑर्डर नहीं किया (Return)", "ta": "ஆர்டர் செய்யவில்லை (RTO)", "hinglish": "Not ordered (Return)"}.get(lang, "Didn’t order (Return)"),
                "value": "I did not order this",
            },
        ]

    return slot_buttons


def disambiguation_prompt(intent: str, language: str, reason: str) -> tuple[str, list[dict[str, str]]]:
    """Ask a targeted forced-choice clarification when semantic confidence is medium."""
    if intent == "prepaid":
        text = {
            "hi": "क्या आप इसे ऑनलाइन (प्रीपेड) में बदलना चाहते हैं या किसी और दिन डिलीवरी करें?",
            "ta": "இதை ஆன்லைன் (Prepaid) முறைக்கு மாற்ற விரும்புகிறீர்களா அல்லது வேறு நாளில் டெலிவரி செய்யலாமா?",
            "hinglish": "Kya aap ise online (prepaid) karna chahte hain ya kisi aur din delivery karein?",
        }.get(language, "Did you want to switch to prepaid, or schedule delivery for another day?")
        return text, build_quick_replies("collecting", "COD_NOT_READY", language)
    if intent == "rto":
        text = {
            "hi": "क्या आप यह ऑर्डर लौटाना (RTO) चाहते हैं या डिलीवरी लेना चाहते हैं?",
            "ta": "இந்த ஆர்டரைத் திருப்பி அனுப்ப வேண்டுமா அல்லது பெற விரும்புகிறீர்களா?",
            "hinglish": "Kya aap ye order return karna chahte hain ya delivery lena chahte hain?",
        }.get(language, "Did you want to return this shipment, or keep it and pick a delivery slot?")
        return text, build_quick_replies("collecting", "CUSTOMER_REFUSED", language)
    if intent == "reattempt":
        text = {
            "hi": "कृपया डिलीवरी का एक उपलब्ध दिन और समय चुनें:",
            "ta": "தயவுசெய்து டெலிவரிக்கு ஒரு நாள் மற்றும் நேரத்தைத் தேர்ந்தெடுக்கவும்:",
            "hinglish": "Please delivery ke liye ek available din aur slot choose kijiye:",
        }.get(language, "Which available delivery day and slot works best for you?")
        return text, build_quick_replies("collecting", "CUSTOMER_NOT_REACHABLE", language)
    text = {
        "hi": "कृपया नीचे से एक विकल्प चुनें या अपना उत्तर लिखें:",
        "ta": "கீழே உள்ள ஒரு விருப்பத்தைத் தேர்ந்தெடுக்கவும்:",
        "hinglish": "Please neeche se ek option choose karein ya apna reply likhein:",
    }.get(language, "Please choose one of the options below:")
    return text, build_quick_replies("collecting", reason, language)
