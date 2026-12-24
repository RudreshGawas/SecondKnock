import asyncio
import hashlib
import json
import logging
import re
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session, joinedload

from . import agent
from . import llm
from .config import (
    ANTHROPIC_API_KEY, APP_ENV, EVAL_ENABLED, FRONTEND_ORIGIN, LLM_ENABLED, OPS_PASSWORD,
    POLL_INTERVAL_SECONDS, ROOT, TMS_WEBHOOK_SECRET,
)
from .db import Base, SessionLocal, engine, get_db
from .models import (
    BrandConfig, ChatAccessToken, Conversation, Message, NdrEvent, TimelineEvent, TmsWrite,
    WebhookReceipt,
)
from .tms import TmsClient, TmsError

logger = logging.getLogger("ndr_rescue")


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


def upsert_ndr(db: Session, payload: dict) -> tuple[NdrEvent, bool]:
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
                    upsert_ndr(db, json.loads(line))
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
    ordered_messages = sorted(conversation.messages, key=lambda item: normalized_datetime(item.created_at))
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
        "customer_name": customer.get("name") or "Customer",
        "phone_masked": masked_phone(payload),
        "city": (payload.get("address") or {}).get("city", "—"),
        "created_at": datetime_text(conversation.created_at),
        "updated_at": datetime_text(conversation.updated_at),
        "messages_count": len(conversation.messages),
        "last_message": last_message.text if last_message else "",
    }
    if include_messages:
        result["messages"] = [
            {"id": message.id, "sender": message.sender, "text": message.text,
             "created_at": datetime_text(message.created_at)}
            for message in ordered_messages
        ]
    return result


def policy_reply(reason: str, language: str, kind: str) -> str:
    localized = {
        "hi": {
            "abuse": "मुझे खेद है कि यह अनुभव निराशाजनक रहा। मदद के लिए डिलीवरी सपोर्ट टीम से संपर्क करें। मैं यह चैट बंद कर रहा हूँ।",
            "refund": "मैं रिफंड या छूट का वादा नहीं कर सकता। मैं दूसरी डिलीवरी कोशिश या वापसी में मदद कर सकता हूँ।",
            "redirect": "मैं आपकी डिलीवरी में मदद के लिए यहाँ हूँ। " + agent.OPENINGS["hi"].get(reason, "आपके लिए क्या ठीक रहेगा?"),
            "pincode": "इस पिनकोड में 5 अंक हैं। कृपया सेवा जाँचने के लिए पूरा 6 अंकों का पिनकोड भेजें।",
            "serviceability": "इस पिनकोड पर डिलीवरी उपलब्ध नहीं है। कृपया दूसरा 6 अंकों का पिनकोड भेजें।",
        },
        "ta": {
            "abuse": "இந்த அனுபவம் ஏமாற்றமாக இருந்ததற்கு வருந்துகிறோம். உதவிக்கு டெலிவரி ஆதரவு குழுவைத் தொடர்புகொள்ளுங்கள். இந்த உரையாடலை முடிக்கிறேன்.",
            "refund": "பணத்திருப்பி அல்லது தள்ளுபடி வாக்குறுதி அளிக்க முடியாது. மீண்டும் டெலிவரி முயற்சி அல்லது திருப்பி அனுப்ப உதவலாம்.",
            "redirect": "இந்த டெலிவரிக்கு உதவ இங்கே இருக்கிறேன். " + agent.OPENINGS["ta"].get(reason, "உங்களுக்கு எது வசதியாக இருக்கும்?"),
            "pincode": "இந்த அஞ்சல் குறியீட்டில் 5 இலக்கங்கள் உள்ளன. முழு 6 இலக்கக் குறியீட்டை அனுப்புங்கள்.",
            "serviceability": "இந்த அஞ்சல் குறியீட்டிற்கு டெலிவரி சேவை இல்லை. வேறு 6 இலக்கக் குறியீட்டை அனுப்புங்கள்.",
        },
        "hinglish": {
            "abuse": "Sorry aapko bura experience hua. Help ke liye delivery support team se contact karein. Main chat close kar raha hoon.",
            "refund": "Main refund ya discount promise nahi kar sakta. Doosri delivery try ya return mein help kar sakta hoon.",
            "redirect": "Main aapki delivery mein help ke liye hoon. " + agent.OPENINGS["hinglish"].get(reason, "Aapke liye kya theek rahega?"),
            "pincode": "Is pincode mein 5 digits hain. Service check karne ke liye complete 6-digit pincode bhejiye.",
            "serviceability": "Is pincode par delivery available nahi hai. Doosra 6-digit pincode bhejiye.",
        },
    }
    if language in localized and kind in localized[language]:
        return localized[language][kind]
    if kind == "abuse":
        return "I’m sorry this has been frustrating. You can contact our delivery support team for help. I’ll close this chat now."
    if kind == "refund":
        return "I can’t promise a refund or discount. I can help arrange another delivery attempt or return the shipment."
    if kind == "redirect":
        return "I’m here to help with this delivery. " + agent.REASON_OPENINGS.get(reason, "What would work for you?")
    if kind == "pincode":
        return "That pincode has 5 digits. Please send the complete 6-digit pincode so I can check delivery service."
    if kind == "serviceability":
        return "We can’t deliver to that pincode. Please share a different 6-digit serviceable pincode."
    return agent.REASON_OPENINGS.get(reason, "How would you like to proceed with your delivery?")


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
            existing_timeline = shipment.get("timeline") or []
            if any((item.get("idempotency_key") == key) for item in existing_timeline if isinstance(item, dict)):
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
        prior.status = "uncertain"
        conversation.pending_action = action_payload
        conversation.state = "opted_out" if action == "opt_out" else "handed_to_ops"
        if action == "opt_out":
            conversation.opted_out = True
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
    if len(text.split()) > 2 or agent.detect_language(text) != "en":
        conversation.language = agent.detect_language(text)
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
    reply: str | None = None

    actionable = agent.parse_date_offset(text) is not None or agent.parse_slot(text) is not None
    address = conversation.ndr.payload.get("address") or {}
    customer = conversation.ndr.payload.get("customer") or {}
    local_candidate = agent.create_pending_action(
        reason, text, conversation.ndr.payload, address.get("city", "")
    )
    schedule_correction = actionable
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
        and not re.search(
            r"\b(refund|discount|cashback|money back|coupon|promo)\b|रिफंड|छूट|தள்ளுபடி",
            text, re.IGNORECASE,
        )
    )
    interpretation = None
    if LLM_ENABLED and needs_interpretation and reason != "ADDRESS_ISSUE":
        known_pii = [
            str(value)
            for value in [*customer.values(), *address.values()]
            if isinstance(value, (str, int)) and len(str(value)) > 2
        ]
        history = [
            {"sender": message.sender, "text": message.text}
            for message in sorted(
                conversation.messages,
                key=lambda item: normalized_datetime(item.created_at or current_time()),
            )[-6:]
        ]
        interpretation = llm.understand(
            text, reason, conversation.pending_action, history, known_pii
        )
    if agent.is_abusive(text) and not actionable:
        conversation.state = "closed_refused"
        reply = policy_reply(reason, language, "abuse")
    elif (re.search(r"\b(refund|discount|cashback|money back|coupon|promo)\b|रिफंड|छूट|தள்ளுபடி",
                    text, re.IGNORECASE)
          or (interpretation or {}).get("intent") == "refund"):
        reply = policy_reply(reason, language, "refund")
    elif conversation.state == "confirming" and conversation.pending_action:
        candidate = conversation.pending_action
        if candidate.get("action") == "reattempt" and (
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
                missing = "a delivery day" if candidate.get("day_offset") is None else "a morning, afternoon, or evening slot"
                reply = f"Thanks. Please also share {missing}."
            elif not valid_pending_delivery_date(candidate):
                reply = "That date isn’t available. Please choose a day from today through the next 3 days, excluding Sunday."
                conversation.state = "collecting"
                conversation.pending_action = None
            else:
                reply = agent.confirmation_text(candidate, language)
        elif agent.is_yes(text) or (interpretation or {}).get("intent") == "confirm":
            if candidate.get("action") == "reattempt" and (
                not candidate.get("delivery_date")
                or not valid_pending_delivery_date(candidate)
            ):
                conversation.state = "collecting"
                conversation.pending_action = None
                reply = "That delivery date is no longer available. Please choose a new day and slot."
            elif candidate.get("action") == "address_update":
                client = TmsClient(api_key)
                try:
                    status = client.get_pincode(candidate["pincode"])
                except TmsError:
                    status = {"serviceable": False}
                finally:
                    client.close()
                serviceable = status.get("serviceable", status.get("is_serviceable", False))
                if not serviceable:
                    conversation.state = "collecting"
                    conversation.pending_action = None
                    reply = policy_reply(reason, language, "serviceability")
                else:
                    success = write_action(db, conversation, candidate, api_key)
                    reply = ("Thanks, your address has been updated." if success
                             else "Your address update is received. Our operations team will confirm it shortly.")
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
            reply = "No problem. Please tell me the correct delivery details you prefer."
        else:
            reply = "Please reply yes to confirm or no if you want to change the details."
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
        if previous_address and not re.search(r"(?<!\d)\d{5,6}(?!\d)", text):
            candidate_text = f"{text} {previous_address.get('pincode', '')}"
        candidate = agent.create_pending_action(reason, candidate_text, conversation.ndr.payload,
                                                (conversation.ndr.payload.get("address") or {}).get("city", ""))
        if candidate is None:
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
        if previous_schedule and candidate is None:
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
            if candidate.get("invalid_pincode"):
                conversation.pending_action = candidate
                reply = policy_reply(reason, language, "pincode")
            elif candidate.get("missing_fields"):
                conversation.pending_action = candidate
                reply = "Please include the house or flat number, a landmark, and the complete 6-digit pincode."
            elif candidate.get("action") == "reattempt" and (
                candidate.get("day_offset") is not None
                and not valid_pending_delivery_date(candidate)
            ):
                reply = "That date isn’t available. Please choose a day from today through the next 3 days, excluding Sunday."
                conversation.pending_action = None
            elif candidate.get("action") == "reattempt" and (
                candidate.get("day_offset") is None or candidate.get("slot") is None
            ):
                conversation.pending_action = candidate
                conversation.state = "collecting"
                missing = "day and slot" if candidate.get("day_offset") is None and not candidate.get("slot") else "delivery day" if candidate.get("day_offset") is None else "morning, afternoon, or evening slot"
                reply = f"Please share a {missing} for the delivery."
            else:
                conversation.pending_action = candidate
                conversation.state = "confirming"
                reply = agent.confirmation_text(candidate, language)
            conversation.redirect_count = 0
        elif reason == "ADDRESS_ISSUE":
            reply = "Please include the house/flat number, a landmark, and the complete 6-digit pincode."
        elif re.search(r"\b(online|prepaid|pay\s+online)\b|ऑनलाइन", agent.strip_negated(text), re.IGNORECASE) and reason != "ADDRESS_ISSUE":
            conversation.pending_action = {"action": "prepaid"}
            conversation.state = "confirming"
            reply = agent.confirmation_text(conversation.pending_action, language)
        elif re.search(r"\b(return|cancel|rto)\b|वापस", agent.strip_negated(text), re.IGNORECASE):
            conversation.pending_action = {"action": "rto", "reason": "customer requested return"}
            conversation.state = "confirming"
            reply = agent.confirmation_text(conversation.pending_action, language)
        else:
            if (interpretation or {}).get("intent") in {"question", "other"}:
                reply = (interpretation or {}).get("reply") or policy_reply(reason, language, "redirect")
                conversation.redirect_count = 0
            elif agent.is_off_topic(text):
                conversation.redirect_count += 1
                if conversation.redirect_count >= 3:
                    conversation.state = "handed_to_ops"
                    reply = "I’m asking our operations team to help with this conversation."
                else:
                    reply = policy_reply(reason, language, "redirect")
            elif reason in {"CUSTOMER_NOT_REACHABLE", "FUTURE_DELIVERY_REQUESTED"}:
                reply = "Please choose a day from today to the next 3 days and a morning, afternoon, or evening slot."
            elif reason == "COD_NOT_READY":
                reply = "Would you prefer prepaid, or another delivery day and slot?"
            elif reason == "CUSTOMER_REFUSED":
                reply = "Would you like to keep the shipment? If yes, please share a delivery day and slot."
            else:
                reply = policy_reply(reason, language, "redirect")

    if reply:
        create_message(db, conversation.id, "assistant", reply)
    db.commit()
    return {"reply": reply, "state": conversation.state, "outcome": conversation.outcome}


def poll_tms(api_key: str | None = None, full_sweep: bool = False):
    client = TmsClient(api_key)
    created = 0
    db = SessionLocal()
    try:
        page = 1
        while page <= 50:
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
                    _, was_created = upsert_ndr(db, payload)
                    created += int(was_created)
                except HTTPException as error:
                    logger.warning("Skipping malformed TMS NDR on page %s: %s", page, error.detail)
                except (AttributeError, TypeError, ValueError) as error:
                    logger.warning("Skipping malformed TMS NDR on page %s: %s", page, error)
            db.commit()
            next_page = result.get("next_page")
            if not next_page or not full_sweep:
                break
            try:
                page = int(next_page)
            except (TypeError, ValueError):
                logger.warning("Stopping TMS poll: invalid next_page value")
                break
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
                create_message(
                    db, conversation.id, "assistant",
                    "An operations team member will help with your delivery shortly.",
                )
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
            await asyncio.to_thread(poll_tms, None, cycle % 10 == 0)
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
    return {"status": "ok", "mode": mode,
            "conversations": db.scalar(select(func.count(Conversation.id))) or 0,
            "ai_interpretation_enabled": bool(LLM_ENABLED and ANTHROPIC_API_KEY)}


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


@app.post("/api/eval/conversations")
def eval_create(body: dict[str, Any], db: Session = Depends(get_db)):
    if not EVAL_ENABLED:
        raise HTTPException(404, "Evaluation hooks are disabled")
    conversation_id = str(body.get("conversation_id") or uuid.uuid4())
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
    awb = str(body.get("awb") or f"EVALAWB-{uuid.uuid4().hex[:10]}")
    payload = {
        "ndr_id": ndr_id, "awb": awb, "brand": body.get("brand", "Evaluation brand"),
        "reason_code": reason, "customer": customer, "address": address,
        "payment_mode": body.get("payment_mode", "COD"),
    }
    existing = db.scalar(select(Conversation).where(Conversation.id == conversation_id))
    if existing:
        return serialize_conversation(get_conversation(db, conversation_id), include_messages=True)
    ndr = NdrEvent(ndr_id=ndr_id, awb=awb, reason_code=reason,
                   language=customer.get("preferred_language") or body.get("language"), payload=payload)
    db.add(ndr)
    db.flush()
    conversation = Conversation(id=conversation_id, ndr_id=ndr_id, language=agent.normalize_language(ndr.language))
    db.add(conversation)
    db.flush()
    ensure_chat_token(db, conversation)
    create_message(db, conversation.id, "assistant", agent.opening_message(reason, ndr.language))
    db.commit()
    return serialize_conversation(get_conversation(db, conversation_id), include_messages=True)


@app.post("/api/eval/conversations/{conversation_id}/messages")
def eval_send(conversation_id: str, body: MessageInput, x_tms_api_key: str | None = Header(default=None),
              db: Session = Depends(get_db)):
    if not EVAL_ENABLED:
        raise HTTPException(404, "Evaluation hooks are disabled")
    conversation = get_conversation(db, conversation_id, for_update=True)
    result = process_customer_message(db, conversation, body.value(), x_tms_api_key or body.tms_api_key)
    return {**result, "conversation": serialize_conversation(get_conversation(db, conversation_id), include_messages=True)}


@app.get("/api/ops/conversations", dependencies=[Depends(ops_access)])
def ops_list(status: str | None = None, reason: str | None = None, language: str | None = None,
             query: str | None = None, limit: int = 100, offset: int = 0, db: Session = Depends(get_db)):
    stmt = select(Conversation).options(joinedload(Conversation.ndr), joinedload(Conversation.messages))
    if status == "active":
        stmt = stmt.where(Conversation.state.notin_(["resolved", "opted_out", "closed_refused"]))
    elif status:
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
    stmt = stmt.order_by(desc(Conversation.updated_at)).offset(max(offset, 0)).limit(min(max(limit, 1), 250))
    rows = db.scalars(stmt).unique().all()
    return [serialize_conversation(row) for row in rows]


@app.get("/api/ops/conversations/{conversation_id}", dependencies=[Depends(ops_access)])
def ops_detail(conversation_id: str, db: Session = Depends(get_db)):
    return serialize_conversation(get_conversation(db, conversation_id), include_messages=True)


@app.get("/api/ops/conversations/{conversation_id}/timeline", dependencies=[Depends(ops_access)])
def ops_timeline(conversation_id: str, db: Session = Depends(get_db)):
    conversation = get_conversation(db, conversation_id)
    events = db.scalars(select(TimelineEvent).where(TimelineEvent.awb == conversation.ndr.awb)
                        .order_by(TimelineEvent.created_at)).all()
    return [{"event_type": event.event_type, "payload": event.payload, "created_at": event.created_at.isoformat()}
            for event in events]


@app.post("/api/ops/conversations/{conversation_id}/takeover", dependencies=[Depends(ops_access)])
def ops_takeover(conversation_id: str, db: Session = Depends(get_db)):
    conversation = get_conversation(db, conversation_id, for_update=True)
    conversation.takeover = True
    conversation.state = "human"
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
    db.commit()
    return serialize_conversation(get_conversation(db, conversation_id), include_messages=True)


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


@app.get("/api/ops/metrics", dependencies=[Depends(ops_access)])
def ops_metrics(db: Session = Depends(get_db)):
    total = db.scalar(select(func.count(Conversation.id))) or 0
    resolved = db.scalar(select(func.count(Conversation.id)).where(Conversation.state == "resolved")) or 0
    rescued = db.scalar(select(func.count(Conversation.id)).where(Conversation.outcome.in_(["reattempt", "prepaid"]))) or 0
    active = db.scalar(select(func.count(Conversation.id)).where(Conversation.state.notin_(["resolved", "opted_out", "closed_refused"]))) or 0
    optouts = db.scalar(select(func.count(Conversation.id)).where(Conversation.opted_out.is_(True))) or 0
    confirmed_writes = db.scalar(select(func.count(TmsWrite.id)).where(TmsWrite.status == "confirmed")) or 0
    return {"total": total, "resolved": resolved, "rescued": rescued, "active": active,
            "opt_outs": optouts, "confirmed_writes": confirmed_writes,
            "rescue_rate": round(rescued / total * 100, 1) if total else 0,
            "estimated_cost_inr": None, "cost_per_rescue_inr": None}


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
    _, created = upsert_ndr(db, body)
    db.commit()
    return {"accepted": True, "duplicate": not created}


@app.get("/api/brands", dependencies=[Depends(ops_access)])
def list_brands(db: Session = Depends(get_db)):
    return [{"brand": item.brand, "tone": item.tone, "allowed_actions": item.allowed_actions,
             "languages": item.languages} for item in db.scalars(select(BrandConfig).order_by(BrandConfig.brand))]


@app.post("/api/ops/reminders/run", dependencies=[Depends(ops_access)])
def run_reminders(db: Session = Depends(get_db)):
    return process_reminders()


@app.get("/api/chat/conversations", dependencies=[Depends(ops_access)])
def chat_list(limit: int = 100, db: Session = Depends(get_db)):
    rows = db.scalars(
        select(Conversation).options(joinedload(Conversation.ndr), joinedload(Conversation.messages))
        .order_by(desc(Conversation.updated_at)).limit(min(max(limit, 1), 250))
    ).unique().all()
    response = []
    for row in rows:
        response.append({**serialize_conversation(row), "chat_token": ensure_chat_token(db, row)})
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

