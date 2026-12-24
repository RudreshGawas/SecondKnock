import pytest

from app import tms
from app.tms import TmsClient, TmsError


class Response:
    def __init__(self, status_code, headers=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.content = b"{}"
        self.text = "response"

    def json(self):
        return {"ok": True}


class FakeHttpClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0)

    def close(self):
        pass


def build_client(monkeypatch, responses):
    fake = FakeHttpClient(responses)
    monkeypatch.setattr(tms.httpx, "Client", lambda timeout: fake)
    monkeypatch.setattr(tms._limiter, "wait", lambda api_key: None)
    monkeypatch.setattr(tms.time, "sleep", lambda delay: None)
    client = TmsClient("test-key")
    client.base_url = "https://tms.invalid"
    client.mock = False
    return client, fake


def test_transient_server_error_retries_with_stable_idempotency_key(monkeypatch):
    client, fake = build_client(monkeypatch, [Response(500), Response(200)])
    result = client.write("AWB123", "reattempt", {"date": "2026-12-25", "slot": "evening"}, "stable-key")
    assert result == {"ok": True}
    assert len(fake.calls) == 2
    assert [call[2]["headers"]["Idempotency-Key"] for call in fake.calls] == ["stable-key", "stable-key"]


def test_non_retryable_client_error_fails_without_retry(monkeypatch):
    client, fake = build_client(monkeypatch, [Response(422)])
    with pytest.raises(TmsError, match="422"):
        client.write("AWB123", "rto", {"reason": "customer"}, "stable-key")
    assert len(fake.calls) == 1


def test_rate_limit_honors_retry_after(monkeypatch):
    client, fake = build_client(monkeypatch, [Response(429, {"Retry-After": "3"}), Response(200)])
    delays = []
    monkeypatch.setattr(tms.time, "sleep", delays.append)
    client.list_ndrs()
    assert delays == [3.0]
    assert len(fake.calls) == 2


def test_transport_errors_are_retried_and_reported_as_tms_errors(monkeypatch):
    class UnreachableClient:
        def request(self, method, url, **kwargs):
            raise tms.httpx.ConnectError(
                "connection refused",
                request=tms.httpx.Request(method, url),
            )

        def close(self):
            pass

    monkeypatch.setattr(tms.httpx, "Client", lambda timeout: UnreachableClient())
    monkeypatch.setattr(tms._limiter, "wait", lambda api_key: None)
    monkeypatch.setattr(tms.time, "sleep", lambda delay: None)
    client = TmsClient("test-key")
    client.base_url = "https://tms.invalid"
    client.mock = False
    with pytest.raises(TmsError, match="unreachable after retries"):
        client.list_ndrs()
