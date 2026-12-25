import random
import threading
import time
from collections import defaultdict, deque
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from .config import TMS_API_KEY, TMS_BASE_URL


class TmsError(RuntimeError):
    pass


class RateLimiter:
    def __init__(self, limit: int = 28, period: float = 60.0):
        self.limit = limit
        self.period = period
        self._calls: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def wait(self, api_key: str):
        while True:
            with self._lock:
                now = time.monotonic()
                calls = self._calls[api_key]
                while calls and now - calls[0] >= self.period:
                    calls.popleft()
                if len(calls) < self.limit:
                    calls.append(now)
                    return
                delay = self.period - (now - calls[0])
            time.sleep(max(delay, 0.05))


_limiter = RateLimiter()


def parse_retry_after(header_value: str | None) -> float:
    if not header_value:
        return 1.0
    try:
        return max(float(header_value), 0.1)
    except ValueError:
        pass
    try:
        retry_at = parsedate_to_datetime(header_value)
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        delay = (retry_at - datetime.now(timezone.utc)).total_seconds()
        return max(min(delay, 60.0), 0.1)
    except (TypeError, ValueError):
        return 1.0


class TmsClient:
    def __init__(self, api_key: str | None = None):
        self.api_key = api_key or TMS_API_KEY
        self.base_url = TMS_BASE_URL
        self.mock = self.base_url.startswith("mock://")
        self.client = httpx.Client(timeout=12.0)

    def close(self):
        self.client.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def _request(self, method: str, path: str, *, payload: dict | None = None,
                 idempotency_key: str | None = None, params: dict | None = None) -> Any:
        if self.mock:
            return {"ok": True, "mock": True}
        if not self.api_key:
            raise TmsError("TMS_API_KEY is required when TMS_BASE_URL is a live URL")
        url = f"{self.base_url}{path}"
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        for attempt in range(5):
            _limiter.wait(self.api_key)
            try:
                response = self.client.request(method, url, json=payload, params=params, headers=headers)
            except httpx.TransportError:
                if attempt == 4:
                    raise TmsError("TMS unreachable after retries")
                time.sleep(min(2 ** attempt + random.random(), 12))
                continue
            if response.status_code == 429:
                if attempt == 4:
                    raise TmsError("TMS rate limit persisted after retries")
                delay = parse_retry_after(response.headers.get("Retry-After"))
                time.sleep(delay)
                continue
            if response.status_code >= 500:
                if attempt == 4:
                    raise TmsError(f"TMS server error: {response.status_code}")
                time.sleep(min(2 ** attempt + random.random(), 12))
                continue
            if response.status_code >= 400:
                raise TmsError(f"TMS rejected request ({response.status_code}): {response.text[:200]}")
            if not response.content:
                return {}
            return response.json()
        raise TmsError("TMS request failed after retries")

    def list_ndrs(self, page: int = 1, per_page: int = 50, status: str = "open"):
        if self.mock:
            return {"data": [], "page": page, "per_page": per_page, "total": 0, "next_page": None}
        return self._request("GET", "/v1/ndr", params={"status": status, "page": page, "per_page": per_page})

    def get_ndr_by_awb(self, awb: str):
        if self.mock:
            return {"data": [], "page": 1, "per_page": 1, "total": 0, "next_page": None}
        return self._request("GET", "/v1/ndr", params={"awb": awb})

    def get_shipment(self, awb: str):
        if self.mock:
            return {"awb": awb, "status": "NDR", "payment_mode": "COD", "opted_out": False, "timeline": []}
        return self._request("GET", f"/v1/shipments/{awb}")

    def get_pincode(self, pincode: str):
        if self.mock:
            valid = len(pincode) == 6 and pincode.isdigit()
            return {"pincode": pincode, "valid": valid, "serviceable": valid}
        return self._request("GET", f"/v1/pincodes/{pincode}")

    def register_webhook(self, url: str):
        return self._request("POST", "/v1/webhooks", payload={"url": url})

    def write(self, awb: str, action: str, payload: dict, idempotency_key: str):
        paths = {
            "reattempt": "reattempt",
            "address_update": "address",
            "prepaid": "payment-mode",
            "rto": "rto",
            "opt_out": "opt-out",
        }
        if action not in paths:
            raise TmsError(f"Unsupported TMS action: {action}")
        return self._request("POST", f"/v1/shipments/{awb}/{paths[action]}",
                             payload=payload, idempotency_key=idempotency_key)


def shipment_matches_action(shipment: dict | None, action: str, data: dict, idempotency_key: str) -> bool:
    if not isinstance(shipment, dict):
        return False
    timeline = shipment.get("timeline") or []
    if any(isinstance(item, dict) and item.get("idempotency_key") == idempotency_key for item in timeline):
        return True
    if action == "reattempt":
        next_attempt = shipment.get("next_attempt")
        if isinstance(next_attempt, dict):
            return (
                str(next_attempt.get("date") or "") == str(data.get("date") or "")
                and str(next_attempt.get("slot") or "").lower() == str(data.get("slot") or "").lower()
            )
    elif action == "address_update":
        addr = shipment.get("address")
        if isinstance(addr, dict):
            return (
                str(addr.get("pincode") or "") == str(data.get("pincode") or "")
                and str(addr.get("line1") or "").strip().lower() == str(data.get("line1") or "").strip().lower()
            )
    elif action == "prepaid":
        mode = str(shipment.get("payment_mode") or "").upper()
        if "PREPAID" in mode:
            return True
        return any(
            isinstance(item, dict) and str(item.get("event") or "").upper() in {"PAYMENT_LINK_SENT", "PAYMENT_MODE_UPDATED"}
            for item in timeline
        )
    elif action == "rto":
        status = str(shipment.get("status") or "").upper()
        if status in {"RTO", "RTO_INITIATED", "RTO_CONFIRMED", "RETURNED", "RETURN_TO_ORIGIN"}:
            return True
        return any(
            isinstance(item, dict) and "RTO" in str(item.get("event") or "").upper()
            for item in timeline
        )
    elif action == "opt_out":
        return shipment.get("opted_out") is True
    return False


def normalize_api_date(day_offset: int, today: date | None = None) -> str:
    ist = timezone(timedelta(hours=5, minutes=30))
    return ((today or datetime.now(ist).date()) + timedelta(days=day_offset)).isoformat()
