import json
import logging
import re
from typing import Any

import httpx

from . import agent
from .config import ANTHROPIC_API_KEY, LLM_ENABLED, LLM_MODEL

logger = logging.getLogger("ndr_rescue.llm")

INTENTS = {
    "schedule", "prepaid", "return", "confirm", "reject", "stop",
    "question", "abusive", "refund", "other",
}
SLOTS = {"morning", "afternoon", "evening"}
PRIVATE_CONTENT_RE = re.compile(
    r"\d|address|pincode|pin\s*code|flat|house|street|landmark|near|opposite|"
    r"पता|घर|पिनकोड|முகவரி|அஞ்சல்\s*குறியீடு",
    re.IGNORECASE,
)
TOOL = {
    "name": "interpret",
    "description": "Classify the customer's delivery intent; do not make or claim changes.",
    "input_schema": {
        "type": "object",
        "required": ["intent"],
        "properties": {
            "intent": {"type": "string", "enum": sorted(INTENTS)},
            "reply": {
                "type": "string",
                "description": "Optional concise customer-facing answer for question or other intents only.",
            },
            "day_offset": {"type": "integer", "description": "Days from today, from 0 to 3"},
            "slot": {"type": "string", "enum": sorted(SLOTS)},
        },
    },
}


def understand(
    text: str,
    reason: str,
    pending: dict | None,
    history: list[dict[str, str]],
    known_pii: list[str],
) -> dict[str, Any] | None:
    if not LLM_ENABLED:
        return None
    if not ANTHROPIC_API_KEY:
        logger.warning("LLM interpretation is enabled but ANTHROPIC_API_KEY is missing")
        return None
    if PRIVATE_CONTENT_RE.search(text):
        return None
    history = [
        item for item in history
        if not PRIVATE_CONTENT_RE.search(item.get("text") or "")
    ]

    sanitized_history = "\n".join(
        f"{item.get('sender', 'customer')}: {agent.mask_pii(item.get('text', ''), known_pii)}"
        for item in history[-6:]
    )
    sanitized_pending = agent.mask_pii(
        json.dumps(pending or {}, ensure_ascii=False), known_pii
    )
    system = (
        f"Today is {agent.today_ist():%A %Y-%m-%d}. NDR reason: {reason}. "
        f"Pending action: {sanitized_pending}. Recent chat: {sanitized_history}. "
        "Classify the intent and, only for question or other, provide a concise helpful reply. "
        "Never claim an action is completed, promise refunds, or infer consent. Use a tool call."
    )
    try:
        response = httpx.post(
            "https://api.anthropic.com/v1/messages",
            timeout=8,
            headers={
                "x-api-key": ANTHROPIC_API_KEY,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": LLM_MODEL,
                "max_tokens": 150,
                "system": system,
                "tools": [TOOL],
                "tool_choice": {"type": "tool", "name": "interpret"},
                "messages": [{
                    "role": "user",
                    "content": agent.mask_pii(text, known_pii),
                }],
            },
        )
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict):
            return None
        content = body.get("content", [])
        result = next(block["input"] for block in content if block.get("type") == "tool_use")
    except (httpx.HTTPError, StopIteration, KeyError, TypeError, ValueError, AttributeError):
        logger.warning("LLM interpretation failed; using local rules")
        return None

    if not isinstance(result, dict):
        return None
    intent = result.get("intent")
    if not isinstance(intent, str) or intent not in INTENTS:
        return None
    output: dict[str, Any] = {"intent": intent}
    reply = result.get("reply")
    if intent in {"question", "other"} and isinstance(reply, str) and reply.strip():
        safe_reply = agent.mask_pii(reply.strip()[:500], known_pii)
        if not agent.contains_forbidden_promise(safe_reply):
            output["reply"] = safe_reply
    offset = result.get("day_offset")
    if isinstance(offset, int) and not isinstance(offset, bool) and 0 <= offset <= 3:
        output["day_offset"] = offset
    slot = result.get("slot")
    if isinstance(slot, str) and slot in SLOTS:
        output["slot"] = slot
    return output
