"""Production-quality TMS sandbox client.

- Bearer auth per tenant key.
- Shared per-key rate limiting (30 req/min) honoured before every call.
- 429 -> waits Retry-After and retries.
- 5xx / network timeouts -> exponential backoff with full jitter, several attempts.
- Writes carry a caller-supplied Idempotency-Key that is reused verbatim across
  transport-level retries, so the TMS deduplicates even when the response is lost.
- Structured, privacy-safe logging: keys and customer data never appear in logs.
"""
from __future__ import annotations

import hashlib
import logging
import random
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from ..config import settings
from .ratelimit import get_rate_limiter

log = logging.getLogger("tms.client")


class TmsError(Exception):
    def __init__(self, message: str, status: int = 0, code: str = "ERROR"):
        super().__init__(message)
        self.status = status
        self.code = code


class TmsRateLimited(TmsError):
    pass


class TmsAuthError(TmsError):
    pass


class TmsValidationError(TmsError):
    pass


class TmsServerError(TmsError):
    pass


class TmsTransportError(TmsError):
    pass


@dataclass
class TmsResponse:
    status: int
    json_: Any = None
    headers: dict = field(default_factory=dict)

    @property
    def data(self) -> dict:
        return self.json_ if isinstance(self.json_, dict) else {}


def key_id(api_key: str) -> str:
    """Stable, non-reversible id for a key: safe to log."""
    return hashlib.sha256(api_key.encode()).hexdigest()[:12]


class TmsClient:
    """One client per TMS API key. Thread-safe."""

    def __init__(self, api_key: str, base_url: str | None = None,
                 max_retries: int = 5, timeout: float = 20.0):
        self.api_key = api_key
        self.base_url = (base_url or settings.tms_base_url).rstrip("/")
        self.max_retries = max_retries
        self.timeout = timeout
        self._limiter = get_rate_limiter()
        self._kid = key_id(api_key)
        self._local = threading.local()

    @property
    def _client(self) -> httpx.Client:
        # One httpx.Client per thread (httpx clients are not guaranteed thread-safe).
        c = getattr(self._local, "client", None)
        if c is None:
            c = httpx.Client(timeout=self.timeout,
                             headers={"Authorization": f"Bearer {self.api_key}",
                                      "Content-Type": "application/json",
                                      "User-Agent": "ndr-rescue/1.0"})
            self._local.client = c
        return c

    # ---------------------------------------------------------------- internals

    def _log(self, event: str, method: str, path: str, status: int = 0, **kw):
        log.info("tms %s %s %s status=%s kid=%s %s",
                 event, method, path, status, self._kid,
                 " ".join(f"{k}={v}" for k, v in kw.items()))

    def request(self, method: str, path: str, body: dict | None = None,
                idempotency_key: str | None = None,
                auth_required: bool = True) -> TmsResponse:
        """Single logical request with rate limiting and retries.

        Retries: 429 (Retry-After), 5xx, transport errors — always with the same
        Idempotency-Key for writes (server-side dedup makes this safe).
        Raises TmsAuthError / TmsValidationError / TmsServerError / TmsTransportError
        only when retries are exhausted or the error is non-retryable.
        """
        headers: dict[str, str] = {}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        attempt = 0
        last_exc: Exception | None = None
        while attempt <= self.max_retries:
            attempt += 1
            wait = self._limiter.acquire(self._kid)
            if wait:
                self._log("rate_limited_local", method, path, wait=round(wait, 1))
            try:
                # absolute URL: our per-thread client has no base_url
                url = f"{self.base_url}{path}"
                resp = self._client.request(method, url, json=body, headers=headers)
            except httpx.TimeoutException as e:
                last_exc = TmsTransportError(f"timeout on {method} {path}")
                self._log("timeout", method, path, attempt=attempt)
            except httpx.HTTPError as e:
                last_exc = TmsTransportError(f"transport error on {method} {path}")
                self._log("transport_error", method, path, attempt=attempt)
            else:
                status = resp.status_code
                if status < 300:
                    self._log("ok", method, path, status, attempt=attempt)
                    return TmsResponse(status, self._safe_json(resp), dict(resp.headers))
                if status == 401:
                    self._log("auth_error", method, path, status)
                    raise TmsAuthError("TMS rejected the API key", status=401, code="AUTH")
                if status == 429:
                    ra = resp.headers.get("Retry-After", "5")
                    try:
                        ra_s = min(float(ra), 60.0)
                    except (TypeError, ValueError):
                        ra_s = 5.0
                    self._log("rate_limited_429", method, path, status, retry_after=ra_s)
                    time.sleep(ra_s)
                    last_exc = TmsRateLimited("rate limited", status=429, code="RATE")
                    continue
                if 500 <= status < 600:
                    self._log("server_error", method, path, status, attempt=attempt)
                    last_exc = TmsServerError(f"TMS 5xx on {method} {path}",
                                              status=status, code="SERVER")
                else:
                    # 4xx validation / not found etc. — non-retryable
                    data = self._safe_json(resp)
                    code = ""
                    if isinstance(data, dict):
                        err = data.get("error") or {}
                        code = err.get("code", "") if isinstance(err, dict) else ""
                    self._log("client_error", method, path, status, code=code)
                    if status == 422:
                        raise TmsValidationError(self._err_text(resp), status=422,
                                                 code=code or "VALIDATION")
                    if status == 404:
                        raise TmsError("not found", status=404, code="NOT_FOUND")
                    raise TmsError(self._err_text(resp), status=status, code=code)
            # backoff with full jitter
            if attempt <= self.max_retries:
                delay = min(0.5 * (2 ** (attempt - 1)), 8.0)
                time.sleep(random.uniform(0, delay))
        raise last_exc or TmsTransportError("request failed")

    @staticmethod
    def _safe_json(resp: httpx.Response) -> Any:
        try:
            return resp.json()
        except Exception:
            return {"raw": resp.text[:200]}

    @staticmethod
    def _err_text(resp: httpx.Response) -> str:
        try:
            data = resp.json()
            err = data.get("error") or {}
            if isinstance(err, dict):
                return str(err.get("message") or err.get("code") or resp.status_code)
        except Exception:
            pass
        return f"HTTP {resp.status_code}"

    # ------------------------------------------------------------------ reads

    def list_ndr(self, status: str | None = "open", page: int = 1,
                 per_page: int | None = None) -> TmsResponse:
        per_page = per_page or settings.poll_page_size
        q = f"?status={status}&page={page}&per_page={per_page}" if status else \
            f"?page={page}&per_page={per_page}"
        return self.request("GET", f"/v1/ndr{q}")

    def find_ndr_by_awb(self, awb: str) -> dict | None:
        from urllib.parse import quote
        r = self.request("GET", f"/v1/ndr?awb={quote(awb)}")
        data = r.data.get("data") or []
        return data[0] if data else None

    def get_shipment(self, awb: str) -> dict:
        return self.request("GET", f"/v1/shipments/{awb}").data

    def get_pincode(self, pincode: str) -> dict:
        return self.request("GET", f"/v1/pincodes/{pincode}").data

    # ----------------------------------------------------------------- writes

    def reattempt(self, awb: str, date: str, slot: str, note: str,
                  idempotency_key: str) -> dict:
        return self.request("POST", f"/v1/shipments/{awb}/reattempt",
                            {"date": date, "slot": slot, "note": note},
                            idempotency_key=idempotency_key).data

    def update_address(self, awb: str, line1: str, landmark: str, city: str,
                       pincode: str, idempotency_key: str) -> dict:
        return self.request("POST", f"/v1/shipments/{awb}/address",
                            {"line1": line1, "landmark": landmark,
                             "city": city, "pincode": pincode},
                            idempotency_key=idempotency_key).data

    def switch_prepaid(self, awb: str, idempotency_key: str) -> dict:
        return self.request("POST", f"/v1/shipments/{awb}/payment-mode",
                            {"mode": "prepaid"}, idempotency_key=idempotency_key).data

    def confirm_rto(self, awb: str, reason: str, idempotency_key: str) -> dict:
        return self.request("POST", f"/v1/shipments/{awb}/rto",
                            {"reason": reason}, idempotency_key=idempotency_key).data

    def opt_out(self, awb: str, idempotency_key: str) -> dict:
        return self.request("POST", f"/v1/shipments/{awb}/opt-out", {},
                            idempotency_key=idempotency_key).data

    def register_webhook(self, url: str) -> dict:
        return self.request("POST", "/v1/webhooks", {"url": url}).data

    # ----------------------------------------------------------- tenant admin

    @staticmethod
    def create_tenant(name: str, base_url: str | None = None) -> dict:
        """No-auth bootstrap call used to self-provision a sandbox key."""
        base = (base_url or settings.tms_base_url).rstrip("/")
        with httpx.Client(timeout=20.0) as client:
            resp = client.post(f"{base}/v1/sandbox/tenants", json={"name": name})
            resp.raise_for_status()
            return resp.json()
