import random
import threading
import time
from collections import defaultdict, deque
from datetime import date, datetime, timedelta, timezone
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


class TmsClient:
    def __init__(self, api_key: str | None = None):
        self.api_key = api_key or TMS_API_KEY
        self.base_url = TMS_BASE_URL
        self.mock = self.base_url.startswith("mock://")
        self.client = httpx.Client(timeout=12.0)

    def close(self):
        self.client.close()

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
            except httpx.TimeoutException:
                if attempt == 4:
                    raise TmsError("TMS request timed out after retries")
                time.sleep(min(2 ** attempt + random.random(), 12))
                continue
            if response.status_code == 429:
                if attempt == 4:
                    raise TmsError("TMS rate limit persisted after retries")
                try:
                    delay = float(response.headers.get("Retry-After", "1"))
                except ValueError:
                    delay = 1.0
                time.sleep(max(delay, 0.1))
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

    def list_ndrs(self, page: int = 1, per_page: int = 50):
        return self._request("GET", "/v1/ndr", params={"status": "open", "page": page, "per_page": per_page})

    def get_shipment(self, awb: str):
        return self._request("GET", f"/v1/shipments/{awb}")

    def get_pincode(self, pincode: str):
        if self.mock:
            return {"pincode": pincode, "serviceable": len(pincode) == 6 and pincode.isdigit()}
        return self._request("GET", f"/v1/pincodes/{pincode}")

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


def normalize_api_date(day_offset: int, today: date | None = None) -> str:
    ist = timezone(timedelta(hours=5, minutes=30))
    return ((today or datetime.now(ist).date()) + timedelta(days=day_offset)).isoformat()
