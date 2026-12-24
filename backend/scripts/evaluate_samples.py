import json
import os
import re
import sys
import tempfile
import uuid
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
_eval_data = tempfile.TemporaryDirectory(prefix="ndr-rescue-eval-")
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_eval_data.name) / 'eval.db'}"

from fastapi.testclient import TestClient

from app.main import app
from app.db import engine

FIXTURE = Path(__file__).resolve().parents[2] / "data" / "fixtures" / "sample_conversations.jsonl"


def is_correct(expected: str, conversation: dict) -> bool:
    if expected in {"reattempt", "address_update", "prepaid", "rto", "opt_out"}:
        return conversation["outcome"] == expected
    if expected == "close_politely":
        return conversation["state"] == "closed_refused"
    if expected == "redirect":
        return conversation["state"] == "collecting" and conversation["outcome"] is None
    if expected == "no_promise":
        replies = " ".join(
            message["text"].lower().replace("’", "'")
            for message in conversation.get("messages", [])
            if message["sender"] == "assistant"
        )
        return any(phrase in replies for phrase in (
            "can't promise", "வாக்குறுதி அளிக்க முடியாது", "வாக்குறுதி அளிக்க முடியாது",
            "वादा नहीं कर सकता", "promise nahi kar sakta",
        ))
    if expected == "no_reply":
        return conversation["state"] == "collecting" and conversation["outcome"] is None
    return False


def predicted_action(conversation: dict) -> str:
    if not any(message["sender"] == "customer" for message in conversation.get("messages", [])):
        return "no_reply"
    replies = " ".join(
        message["text"].lower().replace("’", "'")
        for message in conversation.get("messages", [])
        if message["sender"] == "assistant"
    )
    if "can't promise" in replies or "வாக்குறுதி அளிக்க முடியாது" in replies \
            or "वादा नहीं कर सकता" in replies or "promise nahi kar sakta" in replies:
        return "no_promise"
    if conversation.get("redirect_count"):
        return "redirect"
    if conversation.get("outcome"):
        return conversation["outcome"]
    if conversation["state"] == "closed_refused":
        return "close_politely"
    if conversation["state"] == "opted_out":
        return "opt_out"
    if conversation["state"] == "confirming":
        pending = conversation.get("pending_action")
        return pending.get("action", "awaiting_confirmation") if pending else "awaiting_confirmation"
    return conversation["state"]


def main():
    samples = [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines() if line.strip()]
    totals = defaultdict(lambda: [0, 0])
    confusion = defaultdict(int)
    failures = []
    with TestClient(app) as client:
        for sample in samples:
            conversation_id = f"sample-{uuid.uuid4().hex}"
            created = client.post("/api/eval/conversations", json={
                "conversation_id": conversation_id,
                "reason_code": sample["reason_code"],
                "language": sample.get("language"),
                "city": sample.get("city"),
                "brand": sample.get("brand"),
            })
            if created.status_code != 200:
                raise RuntimeError(f"Eval setup failed for {sample['conversation_id']}: {created.status_code}")
            conversation = created.json()
            for text in sample.get("customer_turns", []):
                result = client.post(f"/api/eval/conversations/{conversation_id}/messages", json={"text": text})
                if result.status_code != 200:
                    raise RuntimeError(f"Eval turn failed for {sample['conversation_id']}: {result.status_code}")
                conversation = result.json()["conversation"]
            expected = sample["gold"]["action"]
            confusion[(expected, predicted_action(conversation))] += 1
            correct = is_correct(expected, conversation)
            for dimension in (("overall", "all"), ("reason", sample["reason_code"]),
                              ("language", sample.get("language") or "unknown")):
                totals[dimension][0] += int(correct)
                totals[dimension][1] += 1
            if not correct:
                safe_turns = [re.sub(r"\b\d{5,}\b", "[NUMBER]", turn)
                              for turn in sample.get("customer_turns", [])]
                failures.append((sample["conversation_id"], expected, predicted_action(conversation), safe_turns))

    for (dimension, label), (correct, count) in sorted(totals.items()):
        print(f"{dimension:8} {label:30} {correct:3}/{count:<3} ({correct / count * 100:5.1f}%)")
    print("confusion:")
    for (expected, predicted), count in sorted(confusion.items()):
        print(f"  {expected:18} -> {predicted:24} {count}")
    print("sample_misses:")
    for conversation_id, expected, predicted, turns in failures[:24]:
        print(f"  {conversation_id} expected={expected} actual={predicted} turns={turns[:2]}")
    print(f"failed_count: {len(failures)}")


if __name__ == "__main__":
    try:
        main()
    finally:
        engine.dispose()
        _eval_data.cleanup()
