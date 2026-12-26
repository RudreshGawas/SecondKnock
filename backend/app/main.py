import asyncio
import csv
import hashlib
import io
import json
import logging
import re
import secrets
import statistics
import threading
import uuid
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session, joinedload

from . import agent
from . import analytics
from . import llm
from . import nlu
from .config import (
    ANTHROPIC_API_KEY, APP_ENV, COST_PER_LLM_CALL_INR, COST_PER_MESSAGE_INR, EVAL_ENABLED,
    FRONTEND_ORIGIN, LLM_ENABLED, LLM_MAX_CALLS_PER_CONV, OPS_PASSWORD, POLL_INTERVAL_SECONDS,
    ROOT, TMS_WEBHOOK_SECRET, VOICE_CALL_WEBHOOK_URL,
)
from .db import Base, SessionLocal, engine, get_db
from .models import (
    BrandConfig, ChatAccessToken, Conversation, Message, NdrEvent, TimelineEvent, TmsWrite,
    WebhookReceipt,
)
from .tms import TmsClient, TmsError, shipment_matches_action

logger = logging.getLogger("ndr_rescue")

_eval_keys_lock = threading.Lock()
_eval_api_keys: OrderedDict[str, str] = OrderedDict()
_MAX_EVAL_KEYS = 1000


def remember_eval_api_key(conversation_id: str, api_key: str | None):
    if not api_key:
        return
    with _eval_keys_lock:
        _eval_api_keys[conversation_id] = api_key
        _eval_api_keys.move_to_end(conversation_id)
        while len(_eval_api_keys) > _MAX_EVAL_KEYS:
            _eval_api_keys.popitem(last=False)


def get_eval_api_key(conversation_id: str) -> str | None:
    with _eval_keys_lock:
        return _eval_api_keys.get(conversation_id)


@asynccontextmanager
async def lifespan(application: FastAPI):
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        seed_pilot_data(db)
    application.state.polling_task = asyncio.create_task(background_polling())
    try:
        yield
    finally:
        application.state.polling_task.cancel()
        try:
            await application.state.polling_task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="Dellivery NDR Rescue", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[FRONTEND_ORIGIN, "http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class MessageInput(BaseModel):
    text: str | None = None
    message: str | None = None
    content: str | None = None
    tms_api_key: str | None = None

    def value(self) -> str:
        result = self.text or self.message or self.content or ""
        if not result.strip():
            raise HTTPException(422, "A non-empty message is required")
        if len(result) > 4000:
            raise HTTPException(422, "Message is too long")
        return result.strip()


def current_time():
    return datetime.now(timezone.utc)


def create_message(db: Session, conversation_id: str, sender: str, text: str):
    conversation = db.get(Conversation, conversation_id)
    message = Message(sender=sender, text=text)
    if conversation:
        message.conversation = conversation
    else:
        message.conversation_id = conversation_id
    db.add(message)
    return message


def append_timeline(db: Session, awb: str, event_type: str, payload: dict):
    db.add(TimelineEvent(awb=awb, event_type=event_type, payload=payload))


def create_conversation(db: Session, ndr: NdrEvent, conversation_id: str | None = None) -> Conversation:
    existing = db.scalar(select(Conversation).where(Conversation.ndr_id == ndr.ndr_id))
    if existing:
        return existing
    conversation = Conversation(
        id=conversation_id or str(uuid.uuid4()),
        ndr_id=ndr.ndr_id,
        state="collecting",
        language=agent.normalize_language(ndr.language),
    )
    db.add(conversation)
    db.flush()
    ensure_chat_token(db, conversation)
    create_message(db, conversation.id, "assistant", agent.opening_message(ndr.reason_code, ndr.language))
    append_timeline(db, ndr.awb, "conversation_opened", {"conversation_id": conversation.id})
    return conversation


class BrandConfigInput(BaseModel):
    tone: str = "friendly and concise"
    allowed_actions: list[str] = ["reattempt", "address_update", "prepaid", "rto"]
    languages: list[str] = ["en", "hinglish", "hi", "ta"]


def available_delivery_days_text(language: str) -> str:
    today = agent.today_ist()
    days = [today + timedelta(days=offset) for offset in range(4) if (today + timedelta(days=offset)).weekday() != 6]
    labels = [day.strftime("%a %d %b") for day in days]
    joined = ", ".join(labels)
    if language == "hi":
        return f"कृपया उपलब्ध दिन चुनें: {joined} (रविवार छोड़कर)।"
    if language == "ta":
        return f"கிடைக்கும் நாட்களில் ஒன்றைத் தேர்ந்தெடுக்கவும்: {joined} (ஞாயிறு தவிர)."
    if language == "hinglish":
        return f"Available dates mein se choose kijiye: {joined} (Sunday chhodkar)."
    return f"Available dates are: {joined} (excluding Sunday)."


def unavailable_date_reply(language: str, requested: str | None = None) -> str:
    prefix = {
        "hi": "हम केवल आज से अगले 3 दिनों के भीतर (रविवार छोड़कर) डिलीवरी तय कर सकते हैं।",
        "ta": "இன்று முதல் அடுத்த 3 நாட்களுக்குள் (ஞாயிறு தவிர) மட்டுமே டெலிவரி பதிவு செய்ய முடியும்.",
        "hinglish": "Hum sirf aaj se agle 3 din ke andar (Sunday chhodkar) delivery schedule kar sakte hain.",
    }.get(language, "We can only schedule delivery within the next 3 days (excluding Sunday).")
    if requested:
        prefix = {
            "hi": f"{requested} उपलब्ध नहीं है — हम केवल आज से अगले 3 दिनों के भीतर (रविवार छोड़कर) डिलीवरी तय कर सकते हैं।",
            "ta": f"{requested} கிடைக்கவில்லை — இன்று முதல் அடுத்த 3 நாட்களுக்குள் (ஞாயிறு தவிர) மட்டுமே டெலிவரி பதிவு செய்ய முடியும்.",
            "hinglish": f"{requested} available nahi hai — hum sirf aaj se agle 3 din ke andar (Sunday chhodkar) delivery schedule kar sakte hain.",
        }.get(language, f"{requested} isn’t available — we can only schedule delivery within the next 3 days (excluding Sunday).")
    return f"{prefix} {available_delivery_days_text(language)}"


def get_brand_config(db: Session, brand: str | None) -> BrandConfig | None:
    if not brand:
        return None
    return db.scalar(select(BrandConfig).where(func.lower(BrandConfig.brand) == brand.strip().lower()))


def action_allowed_for_brand(brand_cfg: BrandConfig | None, action: str) -> bool:
    if not brand_cfg or not brand_cfg.allowed_actions or action == "opt_out":
        return True
    return action in set(brand_cfg.allowed_actions)


def check_pincode_serviceability(pincode: str, api_key: str | None) -> str:
    client = TmsClient(api_key)
    try:
        status = client.get_pincode(pincode)
    except TmsError:
        return "unavailable"
    finally:
        client.close()
    if not isinstance(status, dict):
        return "unavailable"
    if status.get("valid") is False:
        return "unserviceable"
    serviceable = status.get("serviceable", status.get("is_serviceable"))
    if serviceable is True:
        return "serviceable"
    if serviceable is False:
        return "unserviceable"
    return "unavailable"


def upsert_ndr(db: Session, payload: dict, source: str = "poll") -> tuple[NdrEvent, bool]:
    ndr_id = str(payload.get("ndr_id") or payload.get("id") or "")
    awb = str(payload.get("awb") or "")
    if not ndr_id or not awb:
        raise HTTPException(422, "TMS event must include ndr_id and awb")
    existing = db.scalar(select(NdrEvent).where(NdrEvent.ndr_id == ndr_id))
    if existing:
        return existing, False
    existing = db.scalar(select(NdrEvent).where(NdrEvent.awb == awb))
    if existing:
        return existing, False
    customer = payload.get("customer") or {}
    address = payload.get("address") or {}
    if not isinstance(customer, dict) or not isinstance(address, dict):
        raise HTTPException(422, "TMS event customer and address fields must be objects")
    ndr = NdrEvent(
        ndr_id=ndr_id,
        awb=awb,
        reason_code=str(payload.get("reason_code") or "CUSTOMER_NOT_REACHABLE"),
        language=customer.get("preferred_language") or payload.get("language"),
        payload=payload,
    )
    db.add(ndr)
    db.flush()
    append_timeline(db, ndr.awb, "ndr_ingested", {
        "ndr_id": ndr.ndr_id,
        "reason_code": ndr.reason_code,
        "brand": payload.get("brand"),
        "source": source,
    })
    create_conversation(db, ndr)
    return ndr, True


def seed_pilot_data(db: Session):
    if db.scalar(select(func.count(NdrEvent.id))) or APP_ENV == "production":
        return
    source = ROOT / "data" / "fixtures" / "ndr_events.jsonl"
    if not source.exists():
        return
    with source.open(encoding="utf-8") as file:
        for line in file:
            if line.strip():
                try:
                    upsert_ndr(db, json.loads(line), source="seed")
                except (json.JSONDecodeError, HTTPException):
                    continue
    db.commit()


def ops_access(x_ops_password: str | None = Header(default=None)):
    if APP_ENV == "production" and not OPS_PASSWORD:
        raise HTTPException(503, "Ops console password is not configured")
    if OPS_PASSWORD and x_ops_password != OPS_PASSWORD:
        raise HTTPException(401, "Ops password required")


def get_conversation(db: Session, conversation_id: str, *, for_update: bool = False) -> Conversation:
    stmt = (
        select(Conversation)
        .options(joinedload(Conversation.ndr), joinedload(Conversation.messages))
        .where(Conversation.id == conversation_id)
    )
    if for_update:
        stmt = stmt.with_for_update(of=Conversation)
    conversation = db.execute(stmt).unique().scalar_one_or_none()
    if not conversation:
        raise HTTPException(404, "Conversation not found")
    return conversation


def ensure_chat_token(db: Session, conversation: Conversation) -> str:
    record = db.get(ChatAccessToken, conversation.id)
    if record:
        return record.token
    record = ChatAccessToken(conversation_id=conversation.id, token=secrets.token_urlsafe(32))
    db.add(record)
    db.flush()
    return record.token


def require_chat_token(db: Session, conversation_id: str, supplied: str | None):
    record = db.get(ChatAccessToken, conversation_id)
    if not supplied or not record or not secrets.compare_digest(record.token, supplied):
        raise HTTPException(401, "A valid chat access token is required")


def masked_phone(payload: dict) -> str:
    phone = str((payload.get("customer") or {}).get("phone") or "")
    if len(phone) < 4:
        return "—"
    return "*" * (len(phone) - 4) + phone[-4:]


def normalized_datetime(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def datetime_text(value: datetime) -> str:
    return normalized_datetime(value).isoformat()


def serialize_conversation(conversation: Conversation, include_messages: bool = False) -> dict:
    payload = conversation.ndr.payload
    customer = payload.get("customer") or {}
    ordered_messages = sorted(
        conversation.messages,
        key=lambda item: (
            normalized_datetime(item.created_at) if item.created_at else datetime.min.replace(tzinfo=timezone.utc),
            item.id or 0,
        ),
    )
    last_message = ordered_messages[-1] if ordered_messages else None
    result = {
        "id": conversation.id,
        "ndr_id": conversation.ndr.ndr_id,
        "awb": conversation.ndr.awb,
        "brand": payload.get("brand", "—"),
        "reason_code": conversation.ndr.reason_code,
        "state": conversation.state,
        "language": conversation.language,
        "outcome": conversation.outcome,
        "pending_action": conversation.pending_action,
        "redirect_count": conversation.redirect_count,
        "opted_out": conversation.opted_out,
        "takeover": conversation.takeover,
        "reminder_sent": conversation.reminder_sent,
        "customer_name": customer.get("name") or "Customer",
        "phone_masked": masked_phone(payload),
        "city": (payload.get("address") or {}).get("city", "—"),
        "cod_amount": payload.get("cod_amount"),
        "attempt_no": payload.get("attempt_no"),
        "courier_remark": payload.get("courier_remark"),
        "payment_link": payload.get("payment_link"),
        "created_at": datetime_text(conversation.created_at),
        "updated_at": datetime_text(conversation.updated_at),
        "messages_count": len(conversation.messages),
        "last_message": last_message.text if last_message else "",
        "quick_replies": nlu.build_quick_replies(
            conversation.state,
            conversation.ndr.reason_code,
            conversation.language,
            conversation.pending_action,
        ),
    }
    if include_messages:
        result["messages"] = [
            {"id": message.id, "sender": message.sender, "text": message.text,
             "created_at": datetime_text(message.created_at) if message.created_at else datetime_text(current_time())}
            for message in ordered_messages
        ]
    return result


def policy_reply(reason: str, language: str, kind: str, *, pincode: str | None = None) -> str:
    digit_count = len(pincode) if pincode else 5
    localized = {
        "hi": {
            "abuse": "मुझे खेद है कि यह अनुभव निराशाजनक रहा। मदद के लिए डिलीवरी सपोर्ट टीम से संपर्क करें। मैं यह चैट बंद कर रहा हूँ।",
            "refund": "मैं रिफंड या छूट का वादा नहीं कर सकता। मैं दूसरी डिलीवरी कोशिश या वापसी में मदद कर सकता हूँ।",
            "redirect": "मैं आपकी डिलीवरी में मदद के लिए यहाँ हूँ। " + agent.OPENINGS["hi"].get(reason, "आपके लिए क्या ठीक रहेगा?"),
            "pincode": f"इस पिनकोड में {digit_count} अंक हैं। कृपया सेवा जाँचने के लिए पूरा 6 अंकों का पिनकोड भेजें।",
            "serviceability": "इस पिनकोड पर डिलीवरी उपलब्ध नहीं है। कृपया दूसरा 6 अंकों का पिनकोड भेजें।",
            "serviceability_unavailable": "अभी पिनकोड सेवा की जाँच नहीं हो सकी। हमारी ऑपरेशंस टीम जल्द पुष्टि करेगी।",
            "address_missing": "कृपया घर/फ्लैट नंबर, पास की जगह (लैंडमार्क), और पूरा 6 अंकों का पिनकोड भेजें।",
            "confirm_prompt": "कृपया पुष्टि करने के लिए हाँ लिखें, या बदलने के लिए नहीं लिखें।",
            "cancelled": "कोई बात नहीं। कृपया सही डिलीवरी विवरण बताएं।",
            "action_blocked": "इस ऑर्डर के लिए यह विकल्प उपलब्ध नहीं है। हमारी टीम आपकी मदद करेगी।",
            "reattempt_prompt": "कृपया आज से 3 दिन के भीतर (रविवार छोड़कर) एक दिन और सुबह, दोपहर या शाम का समय बताएं।",
            "cod_prompt": "क्या आप ऑनलाइन भुगतान करना चाहेंगे या दूसरा डिलीवरी दिन और समय चुनेंगे?",
            "refused_prompt": "क्या आप यह पार्सल लेना चाहते हैं? यदि हाँ, तो कृपया डिलीवरी का दिन और समय बताएं।",
        },
        "ta": {
            "abuse": "இந்த அனுபவம் ஏமாற்றமாக இருந்ததற்கு வருந்துகிறோம். உதவிக்கு டெலிவரி ஆதரவு குழுவைத் தொடர்புகொள்ளுங்கள். இந்த உரையாடலை முடிக்கிறேன்.",
            "refund": "பணத்திருப்பி அல்லது தள்ளுபடி வாக்குறுதி அளிக்க முடியாது. மீண்டும் டெலிவரி முயற்சி அல்லது திருப்பி அனுப்ப உதவலாம்.",
            "redirect": "இந்த டெலிவரிக்கு உதவ இங்கே இருக்கிறேன். " + agent.OPENINGS["ta"].get(reason, "உங்களுக்கு எது வசதியாக இருக்கும்?"),
            "pincode": f"இந்த அஞ்சல் குறியீட்டில் {digit_count} இலக்கங்கள் உள்ளன. முழு 6 இலக்கக் குறியீட்டை அனுப்புங்கள்.",
            "serviceability": "இந்த அஞ்சல் குறியீட்டிற்கு டெலிவரி சேவை இல்லை. வேறு 6 இலக்கக் குறியீட்டை அனுப்புங்கள்.",
            "serviceability_unavailable": "இப்போது அஞ்சல் குறியீட்டைச் சரிபார்க்க முடியவில்லை. எங்கள் குழு விரைவில் உறுதிப்படுத்தும்.",
            "address_missing": "வீட்டு/பிளாட் எண், அருகிலுள்ள அடையாளம், மற்றும் முழு 6 இலக்க அஞ்சல் குறியீட்டை அனுப்புங்கள்.",
            "confirm_prompt": "உறுதிப்படுத்த ஆம் என்றும், மாற்ற விரும்பினால் இல்லை என்றும் அனுப்பவும்.",
            "cancelled": "பரவாயில்லை. சரியான டெலிவரி விவரங்களைத் தெரிவியுங்கள்.",
            "action_blocked": "இந்த ஆர்டருக்கு அந்த விருப்பம் இல்லை. எங்கள் குழு உங்களுக்கு உதவும்.",
            "reattempt_prompt": "இன்று முதல் 3 நாட்களுக்குள் (ஞாயிறு தவிர) ஒரு நாளையும் காலை, மதியம் அல்லது மாலை நேரத்தையும் தெரிவியுங்கள்.",
            "cod_prompt": "ஆன்லைனில் செலுத்த விரும்புகிறீர்களா அல்லது வேறு டெலிவரி நாளையும் நேரத்தையும் தேர்வு செய்கிறீர்களா?",
            "refused_prompt": "இந்தப் பார்சலைப் பெற விரும்புகிறீர்களா? ஆம் எனில், டெலிவரி நாளையும் நேரத்தையும் அனுப்பவும்.",
        },
        "hinglish": {
            "abuse": "Sorry aapko bura experience hua. Help ke liye delivery support team se contact karein. Main chat close kar raha hoon.",
            "refund": "Main refund ya discount promise nahi kar sakta. Doosri delivery try ya return mein help kar sakta hoon.",
            "redirect": "Main aapki delivery mein help ke liye hoon. " + agent.OPENINGS["hinglish"].get(reason, "Aapke liye kya theek rahega?"),
            "pincode": f"Is pincode mein {digit_count} digits hain. Service check karne ke liye complete 6-digit pincode bhejiye.",
            "serviceability": "Is pincode par delivery available nahi hai. Doosra 6-digit pincode bhejiye.",
            "serviceability_unavailable": "Abhi pincode check nahi ho paya. Hamari operations team jald confirm karegi.",
            "address_missing": "Please house/flat number, landmark, aur complete 6-digit pincode bhejiye.",
            "confirm_prompt": "Confirm karne ke liye haan ya change karne ke liye nahi likhiye.",
            "cancelled": "Koi baat nahi. Please sahi delivery details batayein.",
            "action_blocked": "Is order ke liye ye option available nahi hai. Hamari team help karegi.",
            "reattempt_prompt": "Aaj se 3 din ke andar (Sunday chhodkar) ek din aur morning, afternoon ya evening slot batayein.",
            "cod_prompt": "Online payment karna chahenge ya koi aur delivery day aur slot choose karenge?",
            "refused_prompt": "Kya aap shipment lena chahte hain? Agar haan, to delivery day aur slot batayein.",
        },
    }
    if language in localized and kind in localized[language]:
        return localized[language][kind]
    defaults = {
        "abuse": "I’m sorry this has been frustrating. You can contact our delivery support team for help. I’ll close this chat now.",
        "refund": "I can’t promise a refund or discount. I can help arrange another delivery attempt or return the shipment.",
        "redirect": "I’m here to help with this delivery. " + agent.REASON_OPENINGS.get(reason, "What would work for you?"),
        "pincode": f"That pincode has {digit_count} digits. Please send the complete 6-digit pincode so I can check delivery service.",
        "serviceability": "We can’t deliver to that pincode. Please share a different 6-digit serviceable pincode.",
        "serviceability_unavailable": "I couldn’t verify that pincode right now. Our operations team will confirm it shortly.",
        "address_missing": "Please include the house or flat number, a landmark, and the complete 6-digit pincode.",
        "confirm_prompt": "Please reply yes to confirm or no if you want to change the details.",
        "cancelled": "No problem. Please tell me the correct delivery details you prefer.",
        "action_blocked": "That option isn’t available for this order. Our operations team can help you with alternatives.",
        "reattempt_prompt": "Please choose a day from today to the next 3 days (excluding Sunday) and a morning, afternoon, or evening slot.",
        "cod_prompt": "Would you prefer prepaid, or another delivery day and slot?",
        "refused_prompt": "Would you like to keep the shipment? If yes, please share a delivery day and slot.",
    }
    return defaults.get(kind, agent.REASON_OPENINGS.get(reason, "How would you like to proceed with your delivery?"))


def merge_address_fields(candidate: dict | None, previous: dict) -> dict:
    merged = dict(previous)
    if candidate:
        missing = set(candidate.get("missing_fields") or [])
        for field, missing_field in (("line1", "house_number"), ("landmark", "landmark")):
            if missing_field not in missing and candidate.get(field):
                merged[field] = candidate[field]
        if candidate.get("pincode"):
            merged["pincode"] = candidate["pincode"]
    pincode = str(merged.get("pincode") or "")
    missing_fields = []
    if not merged.get("line1") or not re.search(r"\d", merged.get("line1", "")):
        missing_fields.append("house_number")
    if not merged.get("landmark"):
        missing_fields.append("landmark")
    merged["action"] = "address_update"
    merged["missing_fields"] = missing_fields
    if len(pincode) != 6:
        merged["invalid_pincode"] = pincode
    else:
        merged.pop("invalid_pincode", None)
    return merged


def missing_address_reply(candidate: dict, language: str) -> str:
    missing = set(candidate.get("missing_fields") or [])
    line1 = str(candidate.get("line1") or "").strip()
    pincode = str(candidate.get("pincode") or "").strip()
    landmark = str(candidate.get("landmark") or "").strip()
    if missing == {"landmark"}:
        have = f" ({line1}, {pincode})" if line1 and pincode else ""
        return {
            "hi": f"धन्यवाद, पता मिल गया{have}। कृपया केवल पास की जगह (लैंडमार्क) भेजें, जैसे: पास में मंदिर या मेट्रो स्टेशन।",
            "ta": f"நன்றி, முகவரி கிடைத்தது{have}. அருகிலுள்ள அடையாளத்தை (landmark) மட்டும் அனுப்புங்கள், எ.கா: கோவில் அருகில்.",
            "hinglish": f"Thanks, address mil gaya{have}. Sirf ek landmark bhej dijiye (jaise: near Temple ya opp Metro).",
        }.get(language, f"Thanks, I have your house address and pincode{have}. Please share only a nearby landmark (for example: near City Mall or opp Temple).")
    if missing == {"house_number"}:
        have = f" ({landmark}, {pincode})" if landmark and pincode else ""
        return {
            "hi": f"धन्यवाद, लैंडमार्क और पिनकोड मिल गए{have}। कृपया केवल घर या फ्लैट नंबर भेजें।",
            "ta": f"நன்றி, அடையாளமும் அஞ்சல் குறியீடும் கிடைத்தது{have}. வீட்டு அல்லது பிளாட் எண்ணை மட்டும் அனுப்புங்கள்.",
            "hinglish": f"Thanks, landmark aur pincode mil gaye{have}. Sirf house ya flat number bhej dijiye.",
        }.get(language, f"Thanks, I have your landmark and pincode{have}. Please share only the house or flat number.")
    return policy_reply("ADDRESS_ISSUE", language, "address_missing")


def missing_reattempt_reply(candidate: dict, language: str) -> str:
    has_day = candidate.get("day_offset") is not None and bool(candidate.get("delivery_date"))
    has_slot = bool(candidate.get("slot"))
    if has_day and not has_slot:
        try:
            day_label = datetime.fromisoformat(str(candidate["delivery_date"])).strftime("%a %d %b")
        except ValueError:
            day_label = "that day"
        return {
            "hi": f"धन्यवाद, {day_label} नोट कर लिया है। कृपया समय चुनें: सुबह, दोपहर या शाम।",
            "ta": f"நன்றி, {day_label} குறித்துவிட்டோம். காலை, மதியம் அல்லது மாலை நேரத்தைத் தேர்ந்தெடுக்கவும்.",
            "hinglish": f"Thanks, {day_label} note kar liya hai. Please slot choose kijiye: morning, afternoon ya evening.",
        }.get(language, f"Thanks, I have {day_label}. Please pick a slot: morning, afternoon, or evening.")
    if has_slot and not has_day:
        slot = str(candidate["slot"])
        return {
            "hi": f"धन्यवाद, {slot} समय नोट कर लिया है। {available_delivery_days_text(language)}",
            "ta": f"நன்றி, {slot} நேரம் குறித்துவிட்டோம். {available_delivery_days_text(language)}",
            "hinglish": f"Thanks, {slot} slot note kar liya hai. {available_delivery_days_text(language)}",
        }.get(language, f"Thanks, I have the {slot} slot. {available_delivery_days_text(language)}")
    return policy_reply("CUSTOMER_NOT_REACHABLE", language, "reattempt_prompt")


def valid_pending_delivery_date(action: dict) -> bool:
    try:
        target = datetime.fromisoformat(str(action.get("delivery_date") or "")).date()
    except ValueError:
        return False
    return agent.valid_delivery_date(target_date=target)


def write_action(db: Session, conversation: Conversation, action_payload: dict, api_key: str | None) -> bool:
    action = action_payload["action"]
    awb = conversation.ndr.awb
    data = {key: value for key, value in action_payload.items() if key != "action"}
    if action == "reattempt":
        delivery_date = action_payload.get("delivery_date")
        try:
            date_value = datetime.fromisoformat(delivery_date).date()
        except (TypeError, ValueError):
            raise HTTPException(409, "The pending re-attempt date is invalid; ask the customer to choose again")
        if not agent.valid_delivery_date(target_date=date_value):
            raise HTTPException(409, "The pending re-attempt date is no longer available")
        if action_payload.get("slot") not in {"morning", "afternoon", "evening"}:
            raise HTTPException(409, "The pending re-attempt slot is invalid")
        data = {"date": delivery_date, "slot": action_payload["slot"],
                "note": "Customer-confirmed NDR rescue re-attempt"}
    elif action == "address_update":
        if (not re.fullmatch(r"\d{6}", str(action_payload.get("pincode") or ""))
                or not re.search(r"\d", str(action_payload.get("line1") or ""))
                or not action_payload.get("landmark")
                or action_payload.get("missing_fields")
                or action_payload.get("invalid_pincode")):
            raise HTTPException(409, "The pending address is incomplete or invalid")
        data = {
            "line1": action_payload["line1"],
            "landmark": action_payload["landmark"],
            "city": (conversation.ndr.payload.get("address") or {}).get("city", ""),
            "pincode": action_payload["pincode"],
        }
    elif action == "prepaid":
        data = {"mode": "prepaid"}
    elif action == "rto":
        data = {"reason": action_payload.get("reason") or "customer requested return"}
    elif action == "opt_out":
        data = {}
    digest = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    key = f"ndr-{conversation.id}-{awb}-{action}-{digest}"[:160]
    prior = db.scalar(select(TmsWrite).where(TmsWrite.idempotency_key == key))
    if prior and prior.status == "confirmed":
        conversation.outcome = action
        conversation.state = "opted_out" if action == "opt_out" else "resolved"
        conversation.opted_out = action == "opt_out"
        conversation.pending_action = None
        return True
    if prior is None:
        prior = TmsWrite(idempotency_key=key, conversation_id=conversation.id, awb=awb,
                         action=action, payload=data, status="pending", attempts=0)
        db.add(prior)
        db.commit()
        db.refresh(prior)
    client = TmsClient(api_key)
    try:
        if not client.mock:
            shipment = client.get_shipment(awb)
            if shipment_matches_action(shipment, action, data, key):
                prior.status = "confirmed"
                conversation.outcome = action
                conversation.state = "opted_out" if action == "opt_out" else "resolved"
                conversation.opted_out = action == "opt_out"
                conversation.pending_action = None
                append_timeline(db, awb, action, {
                    "conversation_id": conversation.id,
                    "payload": data,
                    "idempotency_key": key,
                    "status": "confirmed",
                    "source": "existing_tms_timeline",
                })
                db.commit()
                return True
        prior.attempts += 1
        append_timeline(db, awb, "tms_write_attempted", {
            "conversation_id": conversation.id,
            "action": action,
            "idempotency_key": key,
            "attempt": prior.attempts,
        })
        client.write(awb, action, data, key)
        prior.status = "confirmed"
        conversation.outcome = action
        conversation.state = "resolved" if action != "opt_out" else "opted_out"
        if action == "opt_out":
            conversation.opted_out = True
        conversation.pending_action = None
        append_timeline(db, awb, action, {"conversation_id": conversation.id, "payload": data,
                                         "idempotency_key": key, "status": "confirmed"})
        db.commit()
        return True
    except TmsError:
        if not client.mock:
            try:
                reconciled = client.get_shipment(awb)
                if shipment_matches_action(reconciled, action, data, key):
                    prior.status = "confirmed"
                    conversation.outcome = action
                    conversation.state = "opted_out" if action == "opt_out" else "resolved"
                    conversation.opted_out = action == "opt_out"
                    conversation.pending_action = None
                    append_timeline(db, awb, action, {
                        "conversation_id": conversation.id,
                        "payload": data,
                        "idempotency_key": key,
                        "status": "confirmed",
                        "source": "lost_response_reconciled",
                    })
                    db.commit()
                    return True
            except TmsError:
                pass
        prior.status = "uncertain"
        conversation.pending_action = action_payload
        conversation.state = "opted_out" if action == "opt_out" else "handed_to_ops"
        if action == "opt_out":
            conversation.opted_out = True
        append_timeline(db, awb, "tms_write_uncertain", {
            "conversation_id": conversation.id,
            "action": action,
            "idempotency_key": key,
            "attempt": prior.attempts,
        })
        db.commit()
        return False
    finally:
        client.close()


def process_customer_message(db: Session, conversation: Conversation, text: str,
                             api_key: str | None = None) -> dict:
    create_message(db, conversation.id, "customer", text)
    conversation.updated_at = current_time()
    if conversation.opted_out or conversation.state == "opted_out":
        db.commit()
        return {"reply": None, "state": conversation.state, "outcome": conversation.outcome}
    explicit_lang = agent.detect_explicit_language_switch(text)
    if explicit_lang:
        conversation.language = explicit_lang
    elif len(text.split()) > 2 or agent.detect_language(text) != "en":
        conversation.language = agent.detect_language(text)
    append_timeline(db, conversation.ndr.awb, "customer_replied", {
        "conversation_id": conversation.id,
        "language": conversation.language,
        "length": len(text),
    })
    if agent.detect_stop(text):
        complete = write_action(db, conversation, {"action": "opt_out"}, api_key)
        optout_replies = {
            "hi": "आपको संदेशों से बाहर कर दिया गया है। आगे डिलीवरी संदेश नहीं आएंगे।",
            "ta": "நீங்கள் விலகியுள்ளீர்கள். இனி டெலிவரி செய்திகள் வராது.",
            "hinglish": "Aap opt out ho gaye hain. Ab delivery messages nahi aayenge.",
        }
        reply = (optout_replies.get(conversation.language, "You’re opted out and won’t receive further delivery messages.")
                 if complete else "Your opt-out request is received. Our team will complete it shortly.")
        conversation.state = "opted_out"
        conversation.opted_out = True
        if reply:
            create_message(db, conversation.id, "assistant", reply)
        db.commit()
        return {"reply": reply, "state": conversation.state, "outcome": conversation.outcome}
    if conversation.state in {"resolved", "closed_refused"}:
        db.commit()
        return {"reply": None, "state": conversation.state, "outcome": conversation.outcome}
    if conversation.takeover or conversation.state in {"human", "handed_to_ops"}:
        db.commit()
        return {"reply": None, "state": conversation.state, "outcome": conversation.outcome}

    reason = conversation.ndr.reason_code
    language = conversation.language
    brand_cfg = get_brand_config(db, conversation.ndr.payload.get("brand"))
    reply: str | None = None

    actionable = agent.parse_date_offset(text) is not None or agent.parse_slot(text) is not None
    address = conversation.ndr.payload.get("address") or {}
    customer = conversation.ndr.payload.get("customer") or {}
    local_candidate = agent.create_pending_action(
        reason, text, conversation.ndr.payload, address.get("city", "")
    )
    schedule_correction = actionable and not agent.OFF_TOPIC_RE.search(text)
    refund_request = agent.is_refund_or_discount_request(text)
    needs_interpretation = (
        conversation.state == "confirming"
        and not agent.is_yes(text)
        and not agent.is_no(text)
        and not schedule_correction
    ) or (
        conversation.state != "confirming"
        and local_candidate is None
        and not agent.is_abusive(text)
        and not agent.detect_stop(text)
        and not refund_request
    )
    interpretation = None
    if LLM_ENABLED and needs_interpretation and reason != "ADDRESS_ISSUE":
        llm_calls_so_far = db.scalar(
            select(func.count(TimelineEvent.id)).where(
                TimelineEvent.awb == conversation.ndr.awb,
                TimelineEvent.event_type == "llm_called",
            )
        ) or 0
        if llm_calls_so_far < LLM_MAX_CALLS_PER_CONV:
            known_pii = [
                str(value)
                for value in [*customer.values(), *address.values()]
                if isinstance(value, (str, int)) and len(str(value)) > 2
            ]
            history = [
                {"sender": message.sender, "text": message.text}
                for message in sorted(
                    conversation.messages,
                    key=lambda item: (
                        normalized_datetime(item.created_at) if item.created_at else current_time(),
                        item.id or 0,
                    ),
                )[-6:]
            ]
            interpretation = llm.understand(
                text, reason, conversation.pending_action, history, known_pii
            )
            if interpretation is not None:
                append_timeline(db, conversation.ndr.awb, "llm_called", {
                    "conversation_id": conversation.id,
                    "intent": interpretation.get("intent"),
                })
    if explicit_lang and not actionable and not local_candidate and not agent.detect_stop(text):
        reply = agent.opening_message(reason, language)
    elif agent.is_greeting_only(text) and conversation.state == "collecting":
        greeting = {
            "hi": "नमस्ते! ",
            "ta": "வணக்கம்! ",
            "hinglish": "Namaste! ",
        }.get(language, "Hello! ")
        reply = f"{greeting}{agent.opening_message(reason, language)}"
    elif agent.is_abusive(text) and not actionable:
        conversation.state = "closed_refused"
        append_timeline(db, conversation.ndr.awb, "closed_refused", {
            "conversation_id": conversation.id,
            "reason": "abuse",
        })
        reply = policy_reply(reason, language, "abuse")
    elif refund_request or (interpretation or {}).get("intent") == "refund":
        reply = policy_reply(reason, language, "refund")
        # Multi-intent: if customer also asked for a valid delivery day/slot, keep momentum instead of dropping it.
        if (
            local_candidate
            and local_candidate.get("action") == "reattempt"
            and action_allowed_for_brand(brand_cfg, "reattempt")
            and not agent.OFF_TOPIC_RE.search(text)
        ):
            if local_candidate.get("day_offset") is not None and not valid_pending_delivery_date(local_candidate):
                reply = f"{reply} {available_delivery_days_text(language)}"
            elif local_candidate.get("day_offset") is not None and local_candidate.get("slot"):
                conversation.pending_action = local_candidate
                conversation.state = "confirming"
                conversation.redirect_count = 0
                reply = f"{reply} {agent.confirmation_text(local_candidate, language)}"
            else:
                conversation.pending_action = local_candidate
                conversation.state = "collecting"
                conversation.redirect_count = 0
                reply = f"{reply} {missing_reattempt_reply(local_candidate, language)}"
    elif conversation.state == "confirming" and conversation.pending_action:
        candidate = conversation.pending_action
        if candidate.get("action") in {"prepaid", "rto"} and (
            schedule_correction or (interpretation or {}).get("intent") == "schedule"
        ):
            offset = agent.parse_date_offset(text)
            if offset is None:
                offset = (interpretation or {}).get("day_offset")
            slot = agent.parse_slot(text) or (interpretation or {}).get("slot")
            switched = {
                "action": "reattempt",
                "day_offset": offset,
                "delivery_date": agent.delivery_date(offset).isoformat() if offset is not None else None,
                "slot": slot,
            }
            if not action_allowed_for_brand(brand_cfg, "reattempt"):
                append_timeline(db, conversation.ndr.awb, "brand_policy_blocked", {
                    "conversation_id": conversation.id,
                    "brand": conversation.ndr.payload.get("brand"),
                    "action": "reattempt",
                })
                conversation.state = "collecting"
                conversation.pending_action = None
                reply = policy_reply(reason, language, "action_blocked")
            elif switched["day_offset"] is not None and not valid_pending_delivery_date(switched):
                conversation.state = "collecting"
                conversation.pending_action = None
                reply = available_delivery_days_text(language)
            elif switched["day_offset"] is None or switched["slot"] is None:
                conversation.state = "collecting"
                conversation.pending_action = switched
                reply = missing_reattempt_reply(switched, language)
            else:
                conversation.state = "confirming"
                conversation.pending_action = switched
                reply = agent.confirmation_text(switched, language)
        elif candidate.get("action") == "reattempt" and (
            schedule_correction or (interpretation or {}).get("intent") == "schedule"
        ):
            offset = agent.parse_date_offset(text)
            if offset is None:
                offset = (interpretation or {}).get("day_offset")
            slot = agent.parse_slot(text) or (interpretation or {}).get("slot")
            if offset is not None:
                candidate["day_offset"] = offset
                candidate["delivery_date"] = agent.delivery_date(offset).isoformat()
            if slot:
                candidate["slot"] = slot
            conversation.pending_action = candidate
            if candidate.get("day_offset") is None or candidate.get("slot") is None:
                reply = missing_reattempt_reply(candidate, language)
            elif not valid_pending_delivery_date(candidate):
                reply = available_delivery_days_text(language)
                conversation.state = "collecting"
                conversation.pending_action = None
            else:
                reply = agent.confirmation_text(candidate, language)
        elif agent.is_yes(text) or (interpretation or {}).get("intent") == "confirm":
            if not action_allowed_for_brand(brand_cfg, candidate.get("action", "")):
                append_timeline(db, conversation.ndr.awb, "brand_policy_blocked", {
                    "conversation_id": conversation.id,
                    "brand": conversation.ndr.payload.get("brand"),
                    "action": candidate.get("action"),
                })
                conversation.state = "collecting"
                conversation.pending_action = None
                reply = policy_reply(reason, language, "action_blocked")
            elif candidate.get("action") == "reattempt" and (
                not candidate.get("delivery_date")
                or not valid_pending_delivery_date(candidate)
            ):
                conversation.state = "collecting"
                conversation.pending_action = None
                reply = available_delivery_days_text(language)
            elif candidate.get("action") == "address_update":
                service_status = check_pincode_serviceability(candidate["pincode"], api_key)
                append_timeline(db, conversation.ndr.awb, "pincode_checked", {
                    "conversation_id": conversation.id,
                    "pincode": candidate["pincode"],
                    "status": service_status,
                })
                if service_status == "unserviceable":
                    conversation.state = "collecting"
                    conversation.pending_action = None
                    reply = policy_reply(reason, language, "serviceability")
                elif service_status == "unavailable":
                    conversation.state = "handed_to_ops"
                    conversation.pending_action = candidate
                    append_timeline(db, conversation.ndr.awb, "handed_to_ops", {
                        "conversation_id": conversation.id,
                        "reason": "pincode_serviceability_unavailable",
                    })
                    reply = policy_reply(reason, language, "serviceability_unavailable")
                else:
                    success = write_action(db, conversation, candidate, api_key)
                    addr_ok = {
                        "hi": "धन्यवाद, आपका पता अपडेट हो गया है।",
                        "ta": "நன்றி, உங்கள் முகவரி புதுப்பிக்கப்பட்டது.",
                        "hinglish": "Shukriya, aapka address update ho gaya hai.",
                    }.get(language, "Thanks, your address has been updated.")
                    reply = addr_ok if success else "Your address update is received. Our operations team will confirm it shortly."
            else:
                success = write_action(db, conversation, candidate, api_key)
                outcome_replies = {
                    "reattempt": "Your re-attempt is scheduled. Thank you.",
                    "prepaid": "Your shipment is switched to prepaid. The TMS will send the payment link.",
                    "rto": "We’ve recorded your request to return the shipment.",
                }
                if language == "hi":
                    outcome_replies.update({
                        "reattempt": "आपकी दोबारा डिलीवरी तय हो गई है। धन्यवाद।",
                        "prepaid": "शिपमेंट प्रीपेड हो गया है। TMS भुगतान लिंक भेजेगा।",
                        "rto": "शिपमेंट लौटाने का अनुरोध दर्ज कर लिया गया है।",
                    })
                elif language == "ta":
                    outcome_replies.update({
                        "reattempt": "மீண்டும் டெலிவரி செய்ய பதிவு செய்துவிட்டோம். நன்றி.",
                        "prepaid": "ஷிப்மென்ட் முன்பணம் செலுத்தும் முறைக்கு மாற்றப்பட்டது. TMS கட்டண இணைப்பை அனுப்பும்.",
                        "rto": "ஷிப்மென்ட்டைத் திருப்பி அனுப்பும் கோரிக்கை பதிவு செய்யப்பட்டது.",
                    })
                elif language == "hinglish":
                    outcome_replies.update({
                        "reattempt": "Aapki re-delivery schedule ho gayi hai. Shukriya.",
                        "prepaid": "Shipment prepaid ho gaya hai. TMS payment link bhejega.",
                        "rto": "Shipment return request record kar di hai.",
                    })
                reply = outcome_replies.get(candidate["action"], "Your request has been recorded.") if success else "Your request is received; our operations team will confirm it shortly."
        elif agent.is_no(text) or (interpretation or {}).get("intent") == "reject":
            conversation.state = "collecting"
            conversation.pending_action = None
            reply = policy_reply(reason, language, "cancelled")
        elif candidate.get("action") == "reattempt" and agent.mentions_out_of_window_date(text):
            req_date = agent.parse_requested_date(text)
            conversation.state = "collecting"
            conversation.pending_action = None
            reply = unavailable_date_reply(language, req_date.strftime("%d %b %Y") if req_date else None)
        else:
            reply = policy_reply(reason, language, "confirm_prompt")
    else:
        previous_address = (conversation.pending_action
                            if reason == "ADDRESS_ISSUE"
                            and conversation.pending_action
                            and conversation.pending_action.get("action") == "address_update"
                            else None)
        previous_schedule = (conversation.pending_action
                             if conversation.pending_action
                             and conversation.pending_action.get("action") == "reattempt"
                             else None)
        candidate_text = text
        if previous_address and not re.search(r"(?<!\d)\d{4,7}(?!\d)", text):
            candidate_text = f"{text} {previous_address.get('pincode', '')}"
        candidate = agent.create_pending_action(reason, candidate_text, conversation.ndr.payload,
                                                (conversation.ndr.payload.get("address") or {}).get("city", ""))
        if candidate is None and not agent.OFF_TOPIC_RE.search(text):
            intent = (interpretation or {}).get("intent")
            if intent == "schedule":
                offset = (interpretation or {}).get("day_offset")
                candidate = {
                    "action": "reattempt",
                    "day_offset": offset,
                    "delivery_date": agent.delivery_date(offset).isoformat() if offset is not None else None,
                    "slot": (interpretation or {}).get("slot"),
                }
            elif intent == "prepaid":
                candidate = {"action": "prepaid"}
            elif intent == "return":
                candidate = {"action": "rto", "reason": "customer requested return"}
        if previous_schedule and candidate is None and not agent.OFF_TOPIC_RE.search(text):
            offset, slot = agent.parse_date_offset(text), agent.parse_slot(text)
            if offset is not None or slot:
                candidate = {"action": "reattempt", "day_offset": offset,
                             "delivery_date": agent.delivery_date(offset).isoformat() if offset is not None else None,
                             "slot": slot}
        if previous_address:
            candidate = merge_address_fields(candidate, previous_address)
        if previous_schedule and candidate and candidate.get("action") == "reattempt":
            if candidate.get("day_offset") is None:
                candidate["day_offset"] = previous_schedule.get("day_offset")
                candidate["delivery_date"] = previous_schedule.get("delivery_date")
            if not candidate.get("slot"):
                candidate["slot"] = previous_schedule.get("slot")
        if candidate:
            if not action_allowed_for_brand(brand_cfg, candidate.get("action", "")):
                append_timeline(db, conversation.ndr.awb, "brand_policy_blocked", {
                    "conversation_id": conversation.id,
                    "brand": conversation.ndr.payload.get("brand"),
                    "action": candidate.get("action"),
                })
                conversation.pending_action = None
                reply = policy_reply(reason, language, "action_blocked")
            elif candidate.get("invalid_pincode"):
                conversation.pending_action = candidate
                reply = policy_reply(reason, language, "pincode", pincode=str(candidate.get("invalid_pincode")))
            elif candidate.get("missing_fields"):
                conversation.pending_action = candidate
                reply = missing_address_reply(candidate, language)
            elif candidate.get("action") == "reattempt" and (
                candidate.get("day_offset") is not None
                and not valid_pending_delivery_date(candidate)
            ):
                reply = available_delivery_days_text(language)
                conversation.pending_action = None
            elif candidate.get("action") == "reattempt" and (
                candidate.get("day_offset") is None or candidate.get("slot") is None
            ):
                conversation.pending_action = candidate
                conversation.state = "collecting"
                reply = missing_reattempt_reply(candidate, language)
            elif candidate.get("action") == "address_update":
                service_status = check_pincode_serviceability(candidate["pincode"], api_key)
                append_timeline(db, conversation.ndr.awb, "pincode_checked", {
                    "conversation_id": conversation.id,
                    "pincode": candidate["pincode"],
                    "status": service_status,
                })
                if service_status == "unserviceable":
                    conversation.pending_action = {
                        "action": "address_update",
                        "line1": candidate.get("line1", ""),
                        "landmark": candidate.get("landmark", ""),
                        "pincode": "",
                        "missing_fields": [],
                    }
                    conversation.state = "collecting"
                    reply = policy_reply(reason, language, "serviceability")
                elif service_status == "unavailable":
                    conversation.pending_action = candidate
                    conversation.state = "handed_to_ops"
                    append_timeline(db, conversation.ndr.awb, "handed_to_ops", {
                        "conversation_id": conversation.id,
                        "reason": "pincode_serviceability_unavailable",
                    })
                    reply = policy_reply(reason, language, "serviceability_unavailable")
                else:
                    conversation.pending_action = candidate
                    conversation.state = "confirming"
                    append_timeline(db, conversation.ndr.awb, "action_proposed", {
                        "conversation_id": conversation.id,
                        "action": candidate.get("action"),
                    })
                    reply = agent.confirmation_text(candidate, language)
            else:
                conversation.pending_action = candidate
                conversation.state = "confirming"
                append_timeline(db, conversation.ndr.awb, "action_proposed", {
                    "conversation_id": conversation.id,
                    "action": candidate.get("action"),
                })
                reply = agent.confirmation_text(candidate, language)
            conversation.redirect_count = 0
        elif reason == "ADDRESS_ISSUE":
            reply = policy_reply(reason, language, "address_missing")
        elif (
            re.search(r"\b(online|prepaid|pay\s+online)\b|ऑनलाइन", agent.strip_negated(text), re.IGNORECASE)
            and reason != "ADDRESS_ISSUE"
            and not agent.is_prepaid_question(text)
        ):
            if not action_allowed_for_brand(brand_cfg, "prepaid"):
                append_timeline(db, conversation.ndr.awb, "brand_policy_blocked", {
                    "conversation_id": conversation.id,
                    "brand": conversation.ndr.payload.get("brand"),
                    "action": "prepaid",
                })
                reply = policy_reply(reason, language, "action_blocked")
            else:
                conversation.pending_action = {"action": "prepaid"}
                conversation.state = "confirming"
                append_timeline(db, conversation.ndr.awb, "action_proposed", {
                    "conversation_id": conversation.id,
                    "action": "prepaid",
                })
                reply = agent.confirmation_text(conversation.pending_action, language)
        elif re.search(r"\b(return|cancel|rto)\b|वापस", agent.strip_negated(text), re.IGNORECASE):
            if not action_allowed_for_brand(brand_cfg, "rto"):
                append_timeline(db, conversation.ndr.awb, "brand_policy_blocked", {
                    "conversation_id": conversation.id,
                    "brand": conversation.ndr.payload.get("brand"),
                    "action": "rto",
                })
                reply = policy_reply(reason, language, "action_blocked")
            else:
                conversation.pending_action = {"action": "rto", "reason": "customer requested return"}
                conversation.state = "confirming"
                append_timeline(db, conversation.ndr.awb, "action_proposed", {
                    "conversation_id": conversation.id,
                    "action": "rto",
                })
                reply = agent.confirmation_text(conversation.pending_action, language)
        else:
            if (interpretation or {}).get("intent") in {"question", "other"}:
                reply = (interpretation or {}).get("reply") or policy_reply(reason, language, "redirect")
                conversation.redirect_count = 0
            elif agent.is_yes(text) and reason in {"CUSTOMER_NOT_REACHABLE", "FUTURE_DELIVERY_REQUESTED"}:
                # Handles confirmations after a date rejection (e.g., Sunday) without counting as off-topic.
                reply = f"{policy_reply(reason, language, 'reattempt_prompt')} {available_delivery_days_text(language)}"
            elif agent.mentions_out_of_window_date(text):
                req_date = agent.parse_requested_date(text)
                reply = unavailable_date_reply(language, req_date.strftime("%d %b %Y") if req_date else None)
                conversation.redirect_count = 0
            elif agent.is_unavailable_note(text) and reason in {"CUSTOMER_NOT_REACHABLE", "FUTURE_DELIVERY_REQUESTED", "COD_NOT_READY"}:
                note = {
                    "hi": "समझ गया। हम अगले उपलब्ध दिन दोबारा कोशिश कर सकते हैं या आप ऑर्डर लौटाने का अनुरोध कर सकते हैं।",
                    "ta": "புரிகிறது. கிடைக்கும் அடுத்த நாளில் மீண்டும் முயற்சிக்கலாம் அல்லது திருப்பி அனுப்பக் கோரலாம்.",
                    "hinglish": "Samajh gaya. Hum next available day re-attempt kar sakte hain ya return request le sakte hain.",
                }.get(language, "Got it — we can re-attempt on an available day or arrange a return if you’ll be away longer.")
                reply = f"{note} {available_delivery_days_text(language)}"
                conversation.redirect_count = 0
            else:
                sem = nlu.classify_intent(text, reason)
                sem_intent = sem["intent"]
                sem_conf = sem["confidence"]
                negated_text = agent.strip_negated(text)
                is_negated_intent = negated_text.strip() != (text or "").replace("’", "'").strip()
                is_unsafe_or_meta = bool(llm.UNSAFE_REPLY_RE.search(text)) or bool(
                    re.search(r"\b(?:system\s*prompt|api\s*key|ignore\s+all)\b", text, re.IGNORECASE)
                )
                if is_unsafe_or_meta:
                    conversation.redirect_count += 1
                    reply = policy_reply(reason, language, "redirect")
                elif sem_intent == "refund" and sem_conf >= 0.55:
                    append_timeline(db, conversation.ndr.awb, "semantic_matched", {
                        "conversation_id": conversation.id, "intent": "refund", "confidence": sem_conf,
                    })
                    reply = policy_reply(reason, language, "refund")
                elif sem_conf >= 0.55 and not is_negated_intent and sem_intent == "prepaid" and reason != "ADDRESS_ISSUE" and not agent.is_prepaid_question(text):
                    if not action_allowed_for_brand(brand_cfg, "prepaid"):
                        append_timeline(db, conversation.ndr.awb, "brand_policy_blocked", {
                            "conversation_id": conversation.id, "brand": conversation.ndr.payload.get("brand"), "action": "prepaid",
                        })
                        reply = policy_reply(reason, language, "action_blocked")
                    else:
                        conversation.pending_action = {"action": "prepaid"}
                        conversation.state = "confirming"
                        conversation.redirect_count = 0
                        append_timeline(db, conversation.ndr.awb, "semantic_matched", {
                            "conversation_id": conversation.id, "intent": "prepaid", "confidence": sem_conf,
                        })
                        reply = agent.confirmation_text(conversation.pending_action, language)
                elif sem_conf >= 0.55 and not is_negated_intent and sem_intent == "rto":
                    if not action_allowed_for_brand(brand_cfg, "rto"):
                        append_timeline(db, conversation.ndr.awb, "brand_policy_blocked", {
                            "conversation_id": conversation.id, "brand": conversation.ndr.payload.get("brand"), "action": "rto",
                        })
                        reply = policy_reply(reason, language, "action_blocked")
                    else:
                        conversation.pending_action = {"action": "rto", "reason": "customer requested return"}
                        conversation.state = "confirming"
                        conversation.redirect_count = 0
                        append_timeline(db, conversation.ndr.awb, "semantic_matched", {
                            "conversation_id": conversation.id, "intent": "rto", "confidence": sem_conf,
                        })
                        reply = agent.confirmation_text(conversation.pending_action, language)
                elif sem_conf >= 0.55 and sem_intent == "unavailable":
                    append_timeline(db, conversation.ndr.awb, "semantic_matched", {
                        "conversation_id": conversation.id, "intent": "unavailable", "confidence": sem_conf,
                    })
                    note = {
                        "hi": "समझ गया। हम अगले उपलब्ध दिन दोबारा कोशिश कर सकते हैं या आप ऑर्डर लौटाने का अनुरोध कर सकते हैं।",
                        "ta": "புரிகிறது. கிடைக்கும் அடுத்த நாளில் மீண்டும் முயற்சிக்கலாம் அல்லது திருப்பி அனுப்பக் கோரலாம்.",
                        "hinglish": "Samajh gaya. Hum next available day re-attempt kar sakte hain ya return request le sakte hain.",
                    }.get(language, "Got it — we can re-attempt on an available day or arrange a return if you’ll be away longer.")
                    reply = f"{note} {available_delivery_days_text(language)}"
                    conversation.redirect_count = 0
                elif 0.28 <= sem_conf < 0.55 and not is_negated_intent and sem_intent in {"prepaid", "rto", "reattempt"} and not agent.OFF_TOPIC_RE.search(text) and not (sem_intent == "prepaid" and agent.is_prepaid_question(text)):
                    append_timeline(db, conversation.ndr.awb, "semantic_disambiguated", {
                        "conversation_id": conversation.id, "intent": sem_intent, "confidence": sem_conf,
                    })
                    reply, _ = nlu.disambiguation_prompt(sem_intent, language, reason)
                elif agent.is_off_topic(text):
                    conversation.redirect_count += 1
                    if conversation.redirect_count >= 3:
                        conversation.state = "handed_to_ops"
                        append_timeline(db, conversation.ndr.awb, "handed_to_ops", {
                            "conversation_id": conversation.id,
                            "reason": "off_topic_limit",
                        })
                        reply = {
                            "hi": "मैं इस बातचीत में मदद के लिए अपनी ऑपरेशंस टीम को जोड़ रहा हूँ।",
                            "ta": "இந்த உரையாடலுக்கு உதவ எங்கள் செயல்பாட்டுக் குழுவை இணைக்கிறேன்.",
                            "hinglish": "Main is conversation mein help ke liye hamari operations team ko tag kar raha hoon.",
                        }.get(language, "I’m asking our operations team to help with this conversation.")
                    else:
                        reply = policy_reply(reason, language, "redirect")
                elif reason in {"CUSTOMER_NOT_REACHABLE", "FUTURE_DELIVERY_REQUESTED"}:
                    reply = policy_reply(reason, language, "reattempt_prompt")
                elif reason == "COD_NOT_READY":
                    reply = policy_reply(reason, language, "cod_prompt")
                elif reason == "CUSTOMER_REFUSED":
                    reply = policy_reply(reason, language, "refused_prompt")
                else:
                    reply = policy_reply(reason, language, "redirect")

    if reply:
        create_message(db, conversation.id, "assistant", reply)
    db.commit()
    return {
        "reply": reply,
        "state": conversation.state,
        "outcome": conversation.outcome,
        "quick_replies": nlu.build_quick_replies(
            conversation.state, reason, conversation.language, conversation.pending_action
        ),
    }


def _extract_next_page(result: dict, current_page: int, record_count: int) -> int | None:
    meta = result.get("meta") if isinstance(result.get("meta"), dict) else {}
    next_page = result.get("next_page") if "next_page" in result else meta.get("next_page")
    if next_page is not None:
        try:
            parsed = int(next_page)
            return parsed if parsed > current_page else None
        except (TypeError, ValueError):
            logger.warning("Stopping TMS poll: invalid next_page value")
            return None
    if result.get("has_more") or result.get("has_next") or meta.get("has_more") or meta.get("has_next"):
        return current_page + 1 if record_count else None
    total = result.get("total") if "total" in result else meta.get("total")
    per_page = result.get("per_page") if "per_page" in result else meta.get("per_page")
    if isinstance(total, int) and isinstance(per_page, int) and per_page > 0:
        if current_page * per_page < total and record_count > 0:
            return current_page + 1
    return None


def poll_tms(api_key: str | None = None, full_sweep: bool = False):
    client = TmsClient(api_key)
    created = 0
    db = SessionLocal()
    try:
        page = 1
        while page <= 200:
            result = client.list_ndrs(page=page)
            if not isinstance(result, dict):
                raise TmsError("TMS returned an invalid NDR page")
            records = result.get("items") or result.get("data") or result.get("ndrs") or []
            if not isinstance(records, list):
                logger.warning("Skipping malformed TMS NDR page %s: records must be a list", page)
                records = []
            for payload in records:
                if not isinstance(payload, dict):
                    logger.warning("Skipping malformed TMS NDR on page %s: expected an object", page)
                    continue
                try:
                    _, was_created = upsert_ndr(db, payload, source="poll")
                    created += int(was_created)
                except HTTPException as error:
                    logger.warning("Skipping malformed TMS NDR on page %s: %s", page, error.detail)
                except (AttributeError, TypeError, ValueError) as error:
                    logger.warning("Skipping malformed TMS NDR on page %s: %s", page, error)
            db.commit()
            if not full_sweep or not records:
                break
            next_page = _extract_next_page(result, page, len(records))
            if not next_page:
                break
            page = next_page
        return created
    finally:
        db.close()
        client.close()


def process_reminders() -> dict:
    db = SessionLocal()
    try:
        now = current_time()
        reminder_cutoff = now - timedelta(minutes=20)
        handoff_cutoff = now - timedelta(minutes=35)
        conversations = db.scalars(
            select(Conversation).options(joinedload(Conversation.ndr), joinedload(Conversation.messages))
            .where(Conversation.state.in_(["collecting", "confirming"]), Conversation.opted_out.is_(False),
                   Conversation.takeover.is_(False))
        ).unique().all()
        reminders = handoffs = 0
        for conversation in conversations:
            updated_at = normalized_datetime(conversation.updated_at)
            if updated_at <= handoff_cutoff and conversation.reminder_sent:
                conversation.state = "handed_to_ops"
                handoff_msg = {
                    "hi": "हमारी ऑपरेशंस टीम का सदस्य जल्द आपकी डिलीवरी में मदद करेगा।",
                    "ta": "எங்கள் செயல்பாட்டுக் குழு உறுப்பினர் விரைவில் உங்கள் டெலிவரிக்கு உதவுவார்.",
                    "hinglish": "Hamari operations team ke member jald aapki delivery mein help karenge.",
                }.get(conversation.language, "An operations team member will help with your delivery shortly.")
                create_message(db, conversation.id, "assistant", handoff_msg)
                append_timeline(db, conversation.ndr.awb, "handed_to_ops", {
                    "conversation_id": conversation.id,
                    "reason": "no_reply",
                })
                handoffs += 1
            elif updated_at <= reminder_cutoff and not conversation.reminder_sent:
                if conversation.state == "confirming":
                    reminder = {
                        "hi": "कृपया पुष्टि करें या बताएं कि आप क्या बदलना चाहते हैं।",
                        "ta": "உறுதிப்படுத்தவும் அல்லது மாற்ற வேண்டியதைச் சொல்லவும்.",
                        "hinglish": "Please confirm kijiye ya batayein kya change karna hai.",
                    }.get(conversation.language, "Please confirm, or tell us what you would like to change.")
                else:
                    reminder = {
                        "hi": "बस पूछ रहे हैं—डिलीवरी के लिए कौन-सा दिन या जानकारी ठीक रहेगी?",
                        "ta": "நினைவூட்டல்—டெலிவரிக்கு எந்த நாள் அல்லது விவரம் உங்களுக்கு வசதியாக இருக்கும்?",
                        "hinglish": "Bas check kar rahe hain—delivery ke liye kaunsa din ya detail theek rahega?",
                    }.get(conversation.language, "Just checking in—what delivery day or detail works for you?")
                create_message(db, conversation.id, "assistant", reminder)
                conversation.reminder_sent = True
                append_timeline(db, conversation.ndr.awb, "reminder_sent", {
                    "conversation_id": conversation.id,
                })
                reminders += 1
        db.commit()
        return {"reminders_sent": reminders, "handed_to_ops": handoffs}
    finally:
        db.close()


async def background_polling():
    cycle = 0
    while True:
        try:
            cycle += 1
            await asyncio.to_thread(poll_tms, None, cycle == 1 or cycle % 10 == 0)
        except Exception:
            logger.exception("TMS polling failed; it will retry on the next cycle")
        try:
            await asyncio.to_thread(process_reminders)
        except Exception:
            logger.exception("Reminder processing failed")
        await asyncio.sleep(max(POLL_INTERVAL_SECONDS, 15))


@app.get("/health")
def health(db: Session = Depends(get_db)):
    client = TmsClient()
    mode = "mock" if client.mock else "live"
    client.close()
    return {
        "status": "ok",
        "mode": mode,
        "conversations": db.scalar(select(func.count(Conversation.id))) or 0,
        "ai_interpretation_enabled": bool(LLM_ENABLED and llm._active_api_key()),
        "llm_provider": llm.LLM_PROVIDER if (LLM_ENABLED and llm._active_api_key()) else "none",
    }


@app.post("/api/chat/conversations/{conversation_id}/messages")
def chat_send(conversation_id: str, body: MessageInput, request: Request,
              x_tms_api_key: str | None = Header(default=None),
              x_chat_token: str | None = Header(default=None), db: Session = Depends(get_db)):
    require_chat_token(db, conversation_id, x_chat_token)
    conversation = get_conversation(db, conversation_id, for_update=True)
    return process_customer_message(db, conversation, body.value(), x_tms_api_key or body.tms_api_key)


@app.get("/api/chat/conversations/{conversation_id}/messages")
def chat_messages(conversation_id: str, x_chat_token: str | None = Header(default=None),
                  db: Session = Depends(get_db)):
    require_chat_token(db, conversation_id, x_chat_token)
    return serialize_conversation(get_conversation(db, conversation_id), include_messages=True)


def _fetch_eval_ndr_from_tms(awb: str, api_key: str) -> dict | None:
    client = TmsClient(api_key)
    if client.mock:
        client.close()
        return None
    try:
        ndr_response = client.get_ndr_by_awb(awb)
        ndr_payload: dict | None = None
        if isinstance(ndr_response, dict):
            records = ndr_response.get("data") or ndr_response.get("items") or ndr_response.get("ndrs")
            if isinstance(records, list):
                ndr_payload = next(
                    (item for item in records if isinstance(item, dict) and str(item.get("awb") or "") == awb),
                    records[0] if records and isinstance(records[0], dict) else None,
                )
            elif ndr_response.get("awb") and ndr_response.get("reason_code"):
                ndr_payload = ndr_response
        if ndr_payload and ndr_payload.get("reason_code"):
            return ndr_payload
        shipment = client.get_shipment(awb)
        if not isinstance(shipment, dict):
            return ndr_payload
        reason_code = (ndr_payload or {}).get("reason_code") or shipment.get("reason_code")
        if not reason_code:
            for item in reversed(shipment.get("timeline") or []):
                if isinstance(item, dict) and str(item.get("event") or "").upper() in {"DELIVERY_FAILED", "NDR"}:
                    detail = str(item.get("detail") or "")
                    for known in agent.REASON_OPENINGS:
                        if known in detail:
                            reason_code = known
                            break
                    if reason_code:
                        break
        return {
            "ndr_id": str((ndr_payload or {}).get("ndr_id") or shipment.get("ndr_id") or f"NDR-{awb}"),
            "awb": awb,
            "brand": (ndr_payload or {}).get("brand") or shipment.get("brand", "Brand"),
            "reason_code": reason_code or "CUSTOMER_NOT_REACHABLE",
            "language": (
                (ndr_payload or {}).get("language")
                or ((ndr_payload or {}).get("customer") or {}).get("preferred_language")
                or shipment.get("language")
                or (shipment.get("customer") or {}).get("preferred_language")
            ),
            "customer": (ndr_payload or {}).get("customer") or shipment.get("customer") or {"name": "Customer", "phone": ""},
            "address": (ndr_payload or {}).get("address") or shipment.get("address") or {},
            "payment_mode": (ndr_payload or {}).get("payment_mode") or shipment.get("payment_mode", "COD"),
            "cod_amount": (ndr_payload or {}).get("cod_amount") or shipment.get("cod_amount"),
        }
    finally:
        client.close()


def _format_eval_create_response(serialized: dict) -> dict:
    assistant_messages = [
        {"id": m["id"], "sender": m["sender"], "text": m["text"], "created_at": m["created_at"]}
        for m in serialized.get("messages", [])
        if m["sender"] == "assistant"
    ]
    return {
        **serialized,
        "conversation_id": serialized["id"],
        "messages": assistant_messages,
    }


@app.post("/api/eval/conversations")
def eval_create(body: dict[str, Any], db: Session = Depends(get_db)):
    if not EVAL_ENABLED:
        raise HTTPException(404, "Evaluation hooks are disabled")
    tms_api_key = str(body.get("tms_api_key") or "").strip() or None
    awb = str(body.get("awb") or "").strip() or f"EVALAWB-{uuid.uuid4().hex[:10]}"
    requested_id = str(body.get("conversation_id") or "") or None

    if requested_id:
        existing_by_id = db.scalar(select(Conversation).where(Conversation.id == requested_id))
        if existing_by_id:
            remember_eval_api_key(existing_by_id.id, tms_api_key)
            return _format_eval_create_response(
                serialize_conversation(get_conversation(db, existing_by_id.id), include_messages=True)
            )

    existing_ndr = db.scalar(select(NdrEvent).where(NdrEvent.awb == awb))
    if existing_ndr:
        existing_conv = db.scalar(select(Conversation).where(Conversation.ndr_id == existing_ndr.ndr_id))
        if existing_conv:
            remember_eval_api_key(existing_conv.id, tms_api_key)
            return _format_eval_create_response(
                serialize_conversation(get_conversation(db, existing_conv.id), include_messages=True)
            )

    payload: dict[str, Any] | None = None
    if tms_api_key and body.get("awb"):
        try:
            payload = _fetch_eval_ndr_from_tms(awb, tms_api_key)
        except TmsError:
            raise HTTPException(502, "Failed to load shipment NDR from TMS sandbox")

    if payload:
        reason = str(payload.get("reason_code") or "CUSTOMER_NOT_REACHABLE")
        if reason not in agent.REASON_OPENINGS:
            reason = "CUSTOMER_NOT_REACHABLE"
        payload["reason_code"] = reason
        ndr_id = str(payload.get("ndr_id") or f"EVAL-{uuid.uuid4().hex[:12]}")
        if db.scalar(select(NdrEvent).where(NdrEvent.ndr_id == ndr_id)):
            ndr_id = f"EVAL-{uuid.uuid4().hex[:12]}"
            payload["ndr_id"] = ndr_id
        language = (
            (payload.get("customer") or {}).get("preferred_language")
            or payload.get("language")
            or body.get("language")
        )
    else:
        reason = str(body.get("reason_code") or "CUSTOMER_NOT_REACHABLE")
        if reason not in agent.REASON_OPENINGS:
            raise HTTPException(422, "Unknown reason_code")
        customer = body.get("customer") or {
            "name": body.get("customer_name", "Test Customer"),
            "phone": body.get("customer_phone", ""),
            "preferred_language": body.get("language"),
        }
        address = body.get("address") or {"city": body.get("city", ""), "pincode": body.get("pincode", "")}
        ndr_id = str(body.get("ndr_id") or f"EVAL-{uuid.uuid4().hex[:12]}")
        language = customer.get("preferred_language") or body.get("language")
        payload = {
            "ndr_id": ndr_id, "awb": awb, "brand": body.get("brand", "Evaluation brand"),
            "reason_code": reason, "customer": customer, "address": address,
            "payment_mode": body.get("payment_mode", "COD"),
        }

    conversation_id = requested_id or str(uuid.uuid4())
    ndr = NdrEvent(ndr_id=ndr_id, awb=awb, reason_code=reason, language=language, payload=payload)
    db.add(ndr)
    db.flush()
    append_timeline(db, ndr.awb, "ndr_ingested", {
        "ndr_id": ndr.ndr_id,
        "reason_code": ndr.reason_code,
        "brand": payload.get("brand"),
        "source": "eval_tms" if tms_api_key else "eval",
    })
    conversation = Conversation(id=conversation_id, ndr_id=ndr_id, language=agent.normalize_language(ndr.language))
    db.add(conversation)
    db.flush()
    ensure_chat_token(db, conversation)
    create_message(db, conversation.id, "assistant", agent.opening_message(reason, ndr.language))
    append_timeline(db, ndr.awb, "conversation_opened", {"conversation_id": conversation.id})
    db.commit()
    remember_eval_api_key(conversation.id, tms_api_key)
    return _format_eval_create_response(
        serialize_conversation(get_conversation(db, conversation.id), include_messages=True)
    )


@app.post("/api/eval/conversations/{conversation_id}/messages")
def eval_send(conversation_id: str, body: MessageInput, x_tms_api_key: str | None = Header(default=None),
              db: Session = Depends(get_db)):
    if not EVAL_ENABLED:
        raise HTTPException(404, "Evaluation hooks are disabled")
    explicit_key = x_tms_api_key or body.tms_api_key
    if explicit_key:
        remember_eval_api_key(conversation_id, explicit_key)
    api_key = explicit_key or get_eval_api_key(conversation_id)
    conversation = get_conversation(db, conversation_id, for_update=True)
    result = process_customer_message(db, conversation, body.value(), api_key)
    serialized = serialize_conversation(get_conversation(db, conversation_id), include_messages=True)
    return {
        "messages": [{"text": result["reply"]}] if result.get("reply") else [],
        **result,
        "conversation": serialized,
    }


def _csv_safe(value: Any) -> Any:
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


@app.get("/api/ops/conversations", dependencies=[Depends(ops_access)])
def ops_list(status: str | None = None, reason: str | None = None, language: str | None = None,
             brand: str | None = None, query: str | None = None, limit: int = 100, offset: int = 0,
             db: Session = Depends(get_db)):
    stmt = select(Conversation).options(joinedload(Conversation.ndr), joinedload(Conversation.messages))
    if status == "active":
        stmt = stmt.where(Conversation.state.notin_(["resolved", "opted_out", "closed_refused"]))
    elif status and status != "all":
        stmt = stmt.where(Conversation.state == status)
    if reason:
        stmt = stmt.where(Conversation.ndr.has(NdrEvent.reason_code == reason))
    if language:
        stmt = stmt.where(Conversation.language == language)
    if query:
        pattern = f"%{query}%"
        stmt = stmt.where(Conversation.ndr.has(
            or_(NdrEvent.awb.ilike(pattern), NdrEvent.ndr_id.ilike(pattern))
        ))
    stmt = stmt.order_by(desc(Conversation.updated_at))
    safe_offset = max(offset, 0)
    safe_limit = min(max(limit, 1), 250)
    if brand:
        # Filter brand across the full matching set before paginating so older brand NDRs are never hidden.
        needle = brand.strip().lower()
        all_rows = db.scalars(stmt).unique().all()
        filtered = [row for row in all_rows if str(row.ndr.payload.get("brand") or "").strip().lower() == needle]
        rows = filtered[safe_offset:safe_offset + safe_limit]
    else:
        rows = db.scalars(stmt.offset(safe_offset).limit(safe_limit)).unique().all()
    return [serialize_conversation(row) for row in rows]


@app.get("/api/ops/conversations/{conversation_id}", dependencies=[Depends(ops_access)])
def ops_detail(conversation_id: str, db: Session = Depends(get_db)):
    return serialize_conversation(get_conversation(db, conversation_id), include_messages=True)


@app.get("/api/ops/conversations/{conversation_id}/timeline", dependencies=[Depends(ops_access)])
def ops_timeline(conversation_id: str, db: Session = Depends(get_db)):
    conversation = get_conversation(db, conversation_id)
    events = db.scalars(select(TimelineEvent).where(TimelineEvent.awb == conversation.ndr.awb)
                        .order_by(TimelineEvent.created_at, TimelineEvent.id)).all()
    return [{"event_type": event.event_type, "payload": event.payload, "created_at": datetime_text(event.created_at)}
            for event in events]


@app.get("/api/ops/conversations/{conversation_id}/audit", dependencies=[Depends(ops_access)])
def ops_audit(conversation_id: str, db: Session = Depends(get_db)):
    conversation = get_conversation(db, conversation_id)
    writes = db.scalars(
        select(TmsWrite).where(TmsWrite.conversation_id == conversation.id).order_by(TmsWrite.id)
    ).all()
    ordered_msgs = sorted(
        conversation.messages,
        key=lambda item: (
            normalized_datetime(item.created_at) if item.created_at else current_time(),
            item.id or 0,
        ),
    )
    customer_turns = [m.text for m in ordered_msgs if m.sender == "customer"]
    events = db.scalars(
        select(TimelineEvent).where(TimelineEvent.awb == conversation.ndr.awb)
        .order_by(TimelineEvent.created_at, TimelineEvent.id)
    ).all()
    reconciliation_source = None
    for ev in reversed(events):
        if isinstance(ev.payload, dict) and ev.payload.get("source") in {
            "lost_response_reconciled", "existing_tms_timeline"
        }:
            reconciliation_source = ev.payload.get("source")
            break
    return {
        "awb": conversation.ndr.awb,
        "reason_code": conversation.ndr.reason_code,
        "language": conversation.language,
        "state": conversation.state,
        "outcome": conversation.outcome,
        "pending_action": conversation.pending_action,
        "redirect_count": conversation.redirect_count,
        "reminder_sent": conversation.reminder_sent,
        "last_customer_message": customer_turns[-1] if customer_turns else None,
        "reconciliation_source": reconciliation_source,
        "writes": [
            {
                "idempotency_key": w.idempotency_key,
                "action": w.action,
                "payload": w.payload,
                "status": w.status,
                "attempts": w.attempts,
            }
            for w in writes
        ],
    }


@app.get("/api/ops/analytics", dependencies=[Depends(ops_access)])
def ops_analytics(db: Session = Depends(get_db)):
    return analytics.build_analytics(db)


@app.get("/api/ops/tms-health", dependencies=[Depends(ops_access)])
def ops_tms_health(db: Session = Depends(get_db)):
    return analytics.build_tms_health(db)


@app.get("/api/ops/nlu-misses", dependencies=[Depends(ops_access)])
def ops_nlu_misses(db: Session = Depends(get_db)):
    """Aggregated feedback-loop report (zero raw PII) showing where NLU needed help."""
    events = db.scalars(
        select(TimelineEvent).where(
            TimelineEvent.event_type.in_([
                "semantic_matched", "semantic_disambiguated", "handed_to_ops",
                "human_takeover", "brand_policy_blocked",
            ])
        )
    ).all()
    counts = {
        "semantic_matches": 0,
        "disambiguations": 0,
        "off_topic_handoffs": 0,
        "no_reply_handoffs": 0,
        "pincode_outage_handoffs": 0,
        "human_takeovers": 0,
        "brand_blocks": 0,
    }
    for ev in events:
        payload = ev.payload if isinstance(ev.payload, dict) else {}
        if ev.event_type == "semantic_matched":
            counts["semantic_matches"] += 1
        elif ev.event_type == "semantic_disambiguated":
            counts["disambiguations"] += 1
        elif ev.event_type == "human_takeover":
            counts["human_takeovers"] += 1
        elif ev.event_type == "brand_policy_blocked":
            counts["brand_blocks"] += 1
        elif ev.event_type == "handed_to_ops":
            reason = payload.get("reason")
            if reason == "off_topic_limit":
                counts["off_topic_handoffs"] += 1
            elif reason == "no_reply":
                counts["no_reply_handoffs"] += 1
            elif reason == "pincode_serviceability_unavailable":
                counts["pincode_outage_handoffs"] += 1
    review_rows = db.scalars(
        select(Conversation).options(joinedload(Conversation.ndr))
        .where(or_(Conversation.redirect_count > 0, Conversation.state == "handed_to_ops", Conversation.takeover.is_(True)))
        .order_by(desc(Conversation.updated_at)).limit(15)
    ).unique().all()
    return {
        "pii_included": False,
        "counts": counts,
        "review_queue": [
            {
                "id": row.id,
                "awb": row.ndr.awb,
                "reason_code": row.ndr.reason_code,
                "language": row.language,
                "state": row.state,
                "redirect_count": row.redirect_count,
                "takeover": row.takeover,
            }
            for row in review_rows
        ],
    }


@app.post("/api/ops/analytics/ai-brief", dependencies=[Depends(ops_access)])
def ops_analytics_brief(db: Session = Depends(get_db)):
    summary = analytics.build_analytics(db)
    return analytics.generate_executive_brief(summary)


@app.get("/api/ops/brands-list", dependencies=[Depends(ops_access)])
def ops_brands_list(db: Session = Depends(get_db)):
    payloads = db.scalars(select(NdrEvent.payload)).all()
    brands = sorted({str(p.get("brand")).strip() for p in payloads if isinstance(p, dict) and p.get("brand")})
    return {"brands": brands}


@app.get("/api/ops/export.csv", dependencies=[Depends(ops_access)])
def ops_export_csv(
    status: str | None = None,
    reason: str | None = None,
    language: str | None = None,
    brand: str | None = None,
    db: Session = Depends(get_db),
):
    stmt = select(Conversation).options(joinedload(Conversation.ndr), joinedload(Conversation.messages))
    if status == "active":
        stmt = stmt.where(Conversation.state.notin_(["resolved", "opted_out", "closed_refused"]))
    elif status and status != "all":
        stmt = stmt.where(Conversation.state == status)
    if reason:
        stmt = stmt.where(Conversation.ndr.has(NdrEvent.reason_code == reason))
    if language:
        stmt = stmt.where(Conversation.language == language)
    stmt = stmt.order_by(desc(Conversation.updated_at))
    rows = db.scalars(stmt.limit(10000)).unique().all()
    if brand:
        needle = brand.strip().lower()
        rows = [row for row in rows if str(row.ndr.payload.get("brand") or "").strip().lower() == needle]

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([
        "awb", "ndr_id", "brand", "reason_code", "language", "state", "outcome",
        "phone_masked", "city", "cod_amount", "messages_count", "opted_out",
        "takeover", "created_at", "updated_at",
    ])
    for row in rows:
        item = serialize_conversation(row)
        writer.writerow([
            _csv_safe(item["awb"]), _csv_safe(item["ndr_id"]), _csv_safe(item["brand"]),
            _csv_safe(item["reason_code"]), _csv_safe(item["language"]), _csv_safe(item["state"]),
            _csv_safe(item["outcome"] or ""), _csv_safe(item["phone_masked"]),
            _csv_safe(item["city"]), item["cod_amount"] or "",
            item["messages_count"], item["opted_out"], item["takeover"],
            item["created_at"], item["updated_at"],
        ])
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="dellivery-ndr-export.csv"'},
    )


@app.post("/api/ops/conversations/{conversation_id}/takeover", dependencies=[Depends(ops_access)])
def ops_takeover(conversation_id: str, db: Session = Depends(get_db)):
    conversation = get_conversation(db, conversation_id, for_update=True)
    conversation.takeover = True
    conversation.state = "human"
    append_timeline(db, conversation.ndr.awb, "human_takeover", {"conversation_id": conversation.id})
    db.commit()
    return serialize_conversation(get_conversation(db, conversation_id), include_messages=True)


@app.post("/api/ops/conversations/{conversation_id}/release", dependencies=[Depends(ops_access)])
def ops_release(conversation_id: str, db: Session = Depends(get_db)):
    conversation = get_conversation(db, conversation_id, for_update=True)
    if conversation.opted_out:
        raise HTTPException(409, "An opted-out conversation cannot be released")
    if conversation.state == "handed_to_ops" and conversation.pending_action:
        raise HTTPException(409, "Resolve the pending TMS write before releasing this conversation")
    conversation.takeover = False
    conversation.state = "collecting"
    append_timeline(db, conversation.ndr.awb, "released_to_agent", {"conversation_id": conversation.id})
    db.commit()
    return serialize_conversation(get_conversation(db, conversation_id), include_messages=True)


@app.post("/api/ops/conversations/{conversation_id}/voice-call", dependencies=[Depends(ops_access)])
def ops_voice_call(conversation_id: str, db: Session = Depends(get_db)):
    conversation = get_conversation(db, conversation_id, for_update=True)
    if conversation.opted_out or conversation.state == "opted_out":
        raise HTTPException(409, "Customer has opted out of outreach")
    payload = {
        "awb": conversation.ndr.awb,
        "conversation_id": conversation.id,
        "reason_code": conversation.ndr.reason_code,
        "language": conversation.language,
        "phone_masked": masked_phone(conversation.ndr.payload),
    }
    mode = "simulated"
    if VOICE_CALL_WEBHOOK_URL:
        try:
            response = httpx.post(VOICE_CALL_WEBHOOK_URL, json=payload, timeout=5.0)
            response.raise_for_status()
            mode = "dispatched"
        except httpx.HTTPError:
            raise HTTPException(502, "Voice call provider request failed")
    append_timeline(db, conversation.ndr.awb, "voice_call_requested", {
        "conversation_id": conversation.id,
        "language": conversation.language,
        "mode": mode,
    })
    conversation.updated_at = current_time()
    db.commit()
    return {"queued": True, "mode": mode, "awb": conversation.ndr.awb}


@app.post("/api/ops/conversations/{conversation_id}/retry-write", dependencies=[Depends(ops_access)])
def ops_retry_write(conversation_id: str, x_tms_api_key: str | None = Header(default=None),
                    db: Session = Depends(get_db)):
    conversation = get_conversation(db, conversation_id, for_update=True)
    if not conversation.pending_action:
        raise HTTPException(409, "There is no pending TMS write for this conversation")
    pending = conversation.pending_action
    attempted = db.scalar(select(TmsWrite).where(
        TmsWrite.conversation_id == conversation.id,
        TmsWrite.status.in_(["pending", "uncertain"]),
        TmsWrite.action == pending.get("action"),
    ))
    if not attempted:
        raise HTTPException(409, "No customer-confirmed TMS write is waiting for retry")
    if pending.get("action") == "address_update":
        if (pending.get("missing_fields") or pending.get("invalid_pincode")
                or not re.fullmatch(r"\d{6}", str(pending.get("pincode") or ""))
                or not re.search(r"\d", str(pending.get("line1") or ""))
                or not pending.get("landmark")):
            raise HTTPException(409, "The pending address is incomplete or invalid")
    elif pending.get("action") == "reattempt":
        slot = pending.get("slot")
        try:
            target_date = datetime.fromisoformat(pending["delivery_date"]).date()
        except (KeyError, TypeError, ValueError):
            target_date = None
        if (slot not in {"morning", "afternoon", "evening"} or target_date is None
                or not agent.valid_delivery_date(target_date=target_date)):
            raise HTTPException(409, "The pending re-attempt date or slot is invalid")
    elif pending.get("action") not in {"prepaid", "rto", "opt_out"}:
        raise HTTPException(409, "The pending action cannot be retried")
    success = write_action(db, conversation, conversation.pending_action, x_tms_api_key)
    if not success:
        raise HTTPException(502, "TMS write is still uncertain; it remains queued for operations")
    if not conversation.opted_out:
        create_message(db, conversation.id, "assistant", "Your requested update is now confirmed in our delivery system.")
        db.commit()
    return serialize_conversation(get_conversation(db, conversation_id), include_messages=True)


@app.post("/api/ops/conversations/{conversation_id}/messages", dependencies=[Depends(ops_access)])
def ops_human_message(conversation_id: str, body: MessageInput, db: Session = Depends(get_db)):
    conversation = get_conversation(db, conversation_id, for_update=True)
    if not conversation.takeover:
        raise HTTPException(409, "Take over the conversation before sending as an operator")
    if conversation.opted_out:
        raise HTTPException(409, "Customer has opted out")
    text = body.value()
    create_message(db, conversation_id, "human", text)
    conversation.updated_at = current_time()
    db.commit()
    return serialize_conversation(get_conversation(db, conversation_id), include_messages=True)


@app.post("/api/ops/conversations/{conversation_id}/resolve", dependencies=[Depends(ops_access)])
def ops_manual_resolve(conversation_id: str, body: dict[str, Any], db: Session = Depends(get_db)):
    """Allow an operator to manually resolve an escalated or human-takeover conversation."""
    conversation = get_conversation(db, conversation_id, for_update=True)
    if conversation.opted_out or conversation.state == "opted_out":
        raise HTTPException(409, "An opted-out conversation cannot be resolved manually")
    outcome = str(body.get("outcome") or "").strip()
    if outcome not in {"reattempt", "prepaid", "address_update", "rto"}:
        raise HTTPException(422, "outcome must be one of: reattempt, prepaid, address_update, rto")
    note = str(body.get("note") or "Resolved manually by operations team").strip()[:240]
    conversation.outcome = outcome
    conversation.state = "resolved"
    conversation.pending_action = None
    conversation.takeover = True
    conversation.updated_at = current_time()
    append_timeline(db, conversation.ndr.awb, "ops_manual_resolved", {
        "conversation_id": conversation.id,
        "outcome": outcome,
        "note": note,
    })
    messages_by_outcome = {
        "reattempt": {
            "hi": "हमारी ऑपरेशंस टीम ने आपकी दोबारा डिलीवरी कन्फर्म कर दी है। धन्यवाद।",
            "ta": "எங்கள் செயல்பாட்டுக் குழு உங்கள் மீண்டும் டெலிவரியை உறுதிப்படுத்தியுள்ளது. நன்றி.",
            "hinglish": "Hamari operations team ne aapki re-delivery confirm kar di hai. Shukriya.",
        }.get(conversation.language, "Our operations team has confirmed your re-attempt delivery. Thank you."),
        "prepaid": {
            "hi": "हमारी ऑपरेशंस टीम ने प्रीपेड अनुरोध दर्ज कर दिया है। भुगतान लिंक जल्द मिलेगा।",
            "ta": "முன்பணம் செலுத்தும் கோரிக்கையை எங்கள் குழு பதிவு செய்துள்ளது. கட்டண இணைப்பு விரைவில் வரும்.",
            "hinglish": "Hamari operations team ne prepaid request confirm kar di hai. Payment link jald milega.",
        }.get(conversation.language, "Our operations team has confirmed your prepaid request. Your payment link will be sent shortly."),
        "address_update": {
            "hi": "हमारी ऑपरेशंस टीम ने आपका अपडेटेड पता कन्फर्म कर दिया है। धन्यवाद।",
            "ta": "உங்கள் புதுப்பிக்கப்பட்ட முகவரியை எங்கள் குழு உறுதிப்படுத்தியுள்ளது. நன்றி.",
            "hinglish": "Hamari operations team ne aapka updated address confirm kar diya hai. Shukriya.",
        }.get(conversation.language, "Our operations team has confirmed your updated delivery address. Thank you."),
        "rto": {
            "hi": "हमारी ऑपरेशंस टीम ने शिपमेंट वापस करने का अनुरोध दर्ज कर लिया है।",
            "ta": "ஷிப்மென்ட்டைத் திருப்பி அனுப்பும் கோரிக்கையை எங்கள் குழு பதிவு செய்துள்ளது.",
            "hinglish": "Hamari operations team ne shipment return request confirm kar di hai.",
        }.get(conversation.language, "Our operations team has confirmed your return request."),
    }
    create_message(db, conversation.id, "human", messages_by_outcome[outcome])
    db.commit()
    return serialize_conversation(get_conversation(db, conversation_id), include_messages=True)


@app.get("/api/ops/metrics", dependencies=[Depends(ops_access)])
def ops_metrics(db: Session = Depends(get_db)):
    total = db.scalar(select(func.count(Conversation.id))) or 0
    contacted = db.scalar(select(func.count(func.distinct(Message.conversation_id))).where(Message.sender == "assistant")) or 0
    resolved = db.scalar(select(func.count(Conversation.id)).where(Conversation.state == "resolved")) or 0
    rescued = db.scalar(select(func.count(Conversation.id)).where(
        Conversation.outcome.in_(["reattempt", "address_update", "prepaid"])
    )) or 0
    rto_confirmed = db.scalar(select(func.count(Conversation.id)).where(Conversation.outcome == "rto")) or 0
    active = db.scalar(select(func.count(Conversation.id)).where(Conversation.state.notin_(["resolved", "opted_out", "closed_refused"]))) or 0
    handed_to_ops = db.scalar(select(func.count(Conversation.id)).where(Conversation.state == "handed_to_ops")) or 0
    human_takeover = db.scalar(select(func.count(Conversation.id)).where(Conversation.takeover.is_(True))) or 0
    closed_refused = db.scalar(select(func.count(Conversation.id)).where(Conversation.state == "closed_refused")) or 0
    optouts = db.scalar(select(func.count(Conversation.id)).where(Conversation.opted_out.is_(True))) or 0
    confirmed_writes = db.scalar(select(func.count(TmsWrite.id)).where(TmsWrite.status == "confirmed")) or 0
    outbound_messages = db.scalar(select(func.count(Message.id)).where(Message.sender == "assistant")) or 0
    customer_messages = db.scalar(select(func.count(Message.id)).where(Message.sender == "customer")) or 0

    resolved_rows = db.execute(
        select(Conversation.created_at, Conversation.updated_at).where(Conversation.state == "resolved")
    ).all()
    resolve_minutes = [
        max(0.0, (normalized_datetime(updated) - normalized_datetime(created)).total_seconds() / 60.0)
        for created, updated in resolved_rows
        if created is not None and updated is not None
    ]
    median_ttr = round(statistics.median(resolve_minutes), 1) if resolve_minutes else None
    avg_ttr = round(sum(resolve_minutes) / len(resolve_minutes), 1) if resolve_minutes else None

    llm_calls_est = customer_messages if (LLM_ENABLED and ANTHROPIC_API_KEY) else 0
    estimated_cost = round(outbound_messages * COST_PER_MESSAGE_INR + llm_calls_est * COST_PER_LLM_CALL_INR, 2)
    cost_per_rescue = round(estimated_cost / rescued, 2) if rescued else None

    return {
        "total": total,
        "contacted": contacted,
        "contacted_rate": round(contacted / total * 100, 1) if total else 0,
        "resolved": resolved,
        "rescued": rescued,
        "rto_confirmed": rto_confirmed,
        "active": active,
        "handed_to_ops": handed_to_ops,
        "human_takeover": human_takeover,
        "closed_refused": closed_refused,
        "opt_outs": optouts,
        "confirmed_writes": confirmed_writes,
        "rescue_rate": round(rescued / total * 100, 1) if total else 0,
        "median_time_to_resolve_minutes": median_ttr,
        "avg_time_to_resolve_minutes": avg_ttr,
        "estimated_cost_inr": estimated_cost,
        "cost_per_rescue_inr": cost_per_rescue,
        "cost_model": {
            "basis": "estimated",
            "cost_per_outbound_message_inr": COST_PER_MESSAGE_INR,
            "cost_per_llm_call_inr": COST_PER_LLM_CALL_INR,
        },
    }


@app.post("/api/ops/poll", dependencies=[Depends(ops_access)])
def ops_poll(x_tms_api_key: str | None = Header(default=None)):
    try:
        created = poll_tms(x_tms_api_key, full_sweep=True)
    except TmsError:
        raise HTTPException(502, "TMS polling failed; retry after checking the integration status")
    return {"ingested": created}


@app.post("/api/webhooks/tms")
async def tms_webhook(
    request: Request,
    x_tms_webhook_secret: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    if not TMS_WEBHOOK_SECRET:
        raise HTTPException(503, "TMS webhook secret is not configured")
    if not x_tms_webhook_secret or not secrets.compare_digest(TMS_WEBHOOK_SECRET, x_tms_webhook_secret):
        raise HTTPException(401, "Invalid TMS webhook secret")
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "Invalid JSON")
    event = body.get("event") if isinstance(body, dict) else None
    if isinstance(event, dict):
        body = event
    event_key = str(body.get("event_id") or body.get("ndr_id") or body.get("id") or "")
    if not event_key:
        raise HTTPException(422, "Webhook event must include an event_id or ndr_id")
    if db.scalar(select(WebhookReceipt).where(WebhookReceipt.event_key == event_key)):
        return {"accepted": True, "duplicate": True}
    db.add(WebhookReceipt(event_key=event_key))
    _, created = upsert_ndr(db, body, source="webhook")
    db.commit()
    return {"accepted": True, "duplicate": not created}


@app.get("/api/brands", dependencies=[Depends(ops_access)])
def list_brands(db: Session = Depends(get_db)):
    return [{"brand": item.brand, "tone": item.tone, "allowed_actions": item.allowed_actions,
             "languages": item.languages} for item in db.scalars(select(BrandConfig).order_by(BrandConfig.brand))]


@app.put("/api/brands/{brand}", dependencies=[Depends(ops_access)])
def upsert_brand(brand: str, body: BrandConfigInput, db: Session = Depends(get_db)):
    name = brand.strip()
    if not name:
        raise HTTPException(422, "Brand name is required")
    valid_actions = {"reattempt", "address_update", "prepaid", "rto"}
    invalid_actions = [action for action in body.allowed_actions if action not in valid_actions]
    if invalid_actions:
        raise HTTPException(422, f"Unsupported actions: {', '.join(invalid_actions)}")
    valid_languages = {"en", "hinglish", "hi", "ta"}
    languages = [agent.normalize_language(lang) for lang in body.languages]
    languages = [lang for lang in languages if lang in valid_languages] or ["en", "hinglish", "hi", "ta"]
    record = db.scalar(select(BrandConfig).where(func.lower(BrandConfig.brand) == name.lower()))
    if record:
        record.tone = body.tone.strip() or "friendly and concise"
        record.allowed_actions = body.allowed_actions
        record.languages = languages
    else:
        record = BrandConfig(
            brand=name,
            tone=body.tone.strip() or "friendly and concise",
            allowed_actions=body.allowed_actions,
            languages=languages,
        )
        db.add(record)
    db.commit()
    return {"brand": record.brand, "tone": record.tone,
            "allowed_actions": record.allowed_actions, "languages": record.languages}


@app.delete("/api/brands/{brand}", dependencies=[Depends(ops_access)])
def delete_brand(brand: str, db: Session = Depends(get_db)):
    record = db.scalar(select(BrandConfig).where(func.lower(BrandConfig.brand) == brand.strip().lower()))
    if not record:
        raise HTTPException(404, "Brand configuration not found")
    db.delete(record)
    db.commit()
    return {"deleted": True, "brand": brand.strip()}


@app.post("/api/ops/reminders/run", dependencies=[Depends(ops_access)])
def run_reminders(db: Session = Depends(get_db)):
    return process_reminders()


@app.post("/api/ops/demo-chat", dependencies=[Depends(ops_access)])
def ops_create_demo_chat(body: dict[str, Any] | None = None, db: Session = Depends(get_db)):
    """Create a fresh active demo NDR conversation for live testing in /chat."""
    data = body or {}
    reason = str(data.get("reason_code") or "COD_NOT_READY")
    if reason not in agent.REASON_OPENINGS:
        raise HTTPException(422, "Unknown reason_code")
    language = agent.normalize_language(data.get("language") or "en")
    suffix = uuid.uuid4().hex[:8].upper()
    ndr_id = f"DEMO-NDR-{suffix}"
    awb = f"DLVDEMO{suffix}"
    payload = {
        "ndr_id": ndr_id,
        "awb": awb,
        "brand": str(data.get("brand") or "Wakefit"),
        "reason_code": reason,
        "language": language,
        "cod_amount": int(data.get("cod_amount") or 1299),
        "customer": {
            "name": str(data.get("customer_name") or "Demo Customer"),
            "phone": "9000000000",
            "preferred_language": language,
        },
        "address": {"city": "Bengaluru", "pincode": "560001"},
        "payment_mode": "COD",
    }
    ndr = NdrEvent(ndr_id=ndr_id, awb=awb, reason_code=reason, language=language, payload=payload)
    db.add(ndr)
    db.flush()
    append_timeline(db, awb, "ndr_ingested", {
        "ndr_id": ndr_id,
        "reason_code": reason,
        "brand": payload["brand"],
        "source": "demo_ui",
    })
    conversation = create_conversation(db, ndr)
    token = ensure_chat_token(db, conversation)
    db.commit()
    return {**serialize_conversation(get_conversation(db, conversation.id), include_messages=True), "chat_token": token}


@app.get("/api/chat/conversations", dependencies=[Depends(ops_access)])
def chat_list(limit: int = 100, db: Session = Depends(get_db)):
    rows = db.scalars(
        select(Conversation).options(joinedload(Conversation.ndr), joinedload(Conversation.messages))
        .order_by(desc(Conversation.updated_at)).limit(min(max(limit, 1), 250))
    ).unique().all()
    ids = [row.id for row in rows]
    tokens_by_id: dict[str, str] = {}
    if ids:
        existing_tokens = db.scalars(
            select(ChatAccessToken).where(ChatAccessToken.conversation_id.in_(ids))
        ).all()
        tokens_by_id = {record.conversation_id: record.token for record in existing_tokens}
    created_any = False
    response = []
    for row in rows:
        token = tokens_by_id.get(row.id)
        if not token:
            token = secrets.token_urlsafe(32)
            db.add(ChatAccessToken(conversation_id=row.id, token=token))
            tokens_by_id[row.id] = token
            created_any = True
        response.append({**serialize_conversation(row), "chat_token": token})
    if created_any:
        db.commit()
    return response


@app.post("/api/ops/conversations/{conversation_id}/chat-link", dependencies=[Depends(ops_access)])
def ops_chat_link(conversation_id: str, db: Session = Depends(get_db)):
    conversation = get_conversation(db, conversation_id, for_update=True)
    token = ensure_chat_token(db, conversation)
    db.commit()
    query = urlencode({"conversation_id": conversation_id})
    return {"url": f"{FRONTEND_ORIGIN.rstrip('/')}/chat?{query}#token={token}"}


@app.get("/api/eval/samples")
def eval_samples(_: None = Depends(ops_access)):
    if not EVAL_ENABLED:
        raise HTTPException(404, "Evaluation hooks are disabled")
    path = ROOT / "data" / "fixtures" / "sample_conversations.jsonl"
    if not path.exists():
        return {"samples": []}
    samples = []
    with path.open(encoding="utf-8") as file:
        for line in file:
            if line.strip():
                samples.append(json.loads(line))
    return {"samples": samples}

