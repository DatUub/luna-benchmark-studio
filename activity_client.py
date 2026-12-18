"""Stdlib-only HTTP client for the actiVIty Luna endpoints.

Pure Python standard library (urllib.request, urllib.error, json). Every
public function requires explicit opt-in before any socket is opened:

* ``connect_activity`` is the master switch. When it is False (the default
  everywhere in Luna) every call raises :class:`OptInRequired` *before*
  building a request or touching the network. Zero fetching, zero sending.
* ``pair`` additionally requires ``transparency_accepted=True`` so the
  transparency screen gate cannot be bypassed by a stray caller.
* ``upload_draft`` retries transient failures only when
  ``auto_retry=True`` (the ``auto_send_runs`` opt-in). Manual sends get
  exactly one attempt.

Server contract (activity-bot ``api_server.py``):

* ``GET  /health``            -> 200 {"ok": true, ...}
* ``POST /luna/pair``         {"code", "device_label"} -> 200 {"token", "discord_id", "transparency"}
* ``POST /luna/unlink``       (Bearer token) -> 200 {"unlinked": true}
* ``GET  /luna/assignments``  (Bearer token) -> 200 {"discord_id", "assignments": [...]}
* ``POST /luna/drafts``       (Bearer token) {"run_code", "console", "crashed", "pc_info", "payload"}
  -> 200 accepted / 202 late-awaiting-override / 422 quarantined
     ({"quarantined": true, "pii_counts": {...}}) / 401 / 404 / 409 /
     422 hardware_profile_mismatch
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Optional

__all__ = [
    "ActivityClientError",
    "ActivityNetworkError",
    "OptInRequired",
    "TransparencyRequired",
    "health",
    "pair",
    "unlink",
    "fetch_assignments",
    "upload_draft",
]

DEFAULT_TIMEOUT = 10
UPLOAD_MAX_ATTEMPTS_WITH_RETRY = 3


class ActivityClientError(Exception):
    """HTTP-level failure returned by the server."""

    def __init__(self, message: str, *, status: int = 0, payload: Optional[dict] = None):
        super().__init__(message)
        self.status = status
        self.payload = payload or {}


class ActivityNetworkError(ActivityClientError):
    """Transport failure (DNS, connection refused, timeout, ...)."""


class OptInRequired(PermissionError):
    """Raised before any network access when connect_activity is OFF."""


class TransparencyRequired(PermissionError):
    """Raised before any network access when transparency was not accepted."""


def _resolve_opt_in(settings: Optional[dict], connect_activity: Optional[bool]) -> bool:
    """Explicit opt-in resolution. Missing/ambiguous state means OFF."""
    if connect_activity is not None:
        return bool(connect_activity)
    if isinstance(settings, dict):
        return bool(settings.get("connect_activity", False))
    return False


def _require_opt_in(settings: Optional[dict] = None, connect_activity: Optional[bool] = None) -> None:
    if not _resolve_opt_in(settings, connect_activity):
        raise OptInRequired(
            "actiVIty connection is OFF (connect_activity=False); refusing to open any socket."
        )


def _opener(opener: Optional[Callable]) -> Callable:
    return opener if opener is not None else urllib.request.urlopen


def _parse_body(raw: bytes) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {"value": parsed}


def _request_json(
    base_url: str,
    method: str,
    path: str,
    *,
    body: Optional[dict] = None,
    token: str = "",
    timeout: float = DEFAULT_TIMEOUT,
    opener: Optional[Callable] = None,
) -> tuple[int, dict]:
    """One HTTP round trip. Returns (status, payload); HTTP errors do not raise."""
    url = str(base_url or "").rstrip("/") + path
    headers = {"Accept": "application/json", "User-Agent": "LUNA-Benchmark-Studio"}
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _opener(opener)(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 0) or getattr(response, "code", 0) or 200)
            raw = response.read() if hasattr(response, "read") else b""
    except urllib.error.HTTPError as error:
        raw = b""
        try:
            raw = error.read() or b""
        except Exception:
            raw = b""
        return int(error.code), _parse_body(raw)
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as error:
        raise ActivityNetworkError(f"Network error contacting actiVIty at {url}: {error}") from error
    return status, _parse_body(raw if isinstance(raw, (bytes, bytearray)) else b"")


def health(base_url: str, *, settings: Optional[dict] = None, connect_activity: Optional[bool] = None,
           timeout: float = DEFAULT_TIMEOUT, opener: Optional[Callable] = None) -> dict:
    """GET /health. Requires the master opt-in; OFF means no socket at all."""
    _require_opt_in(settings, connect_activity)
    status, payload = _request_json(base_url, "GET", "/health", timeout=timeout, opener=opener)
    if status != 200:
        raise ActivityClientError(f"/health returned HTTP {status}: {payload.get('error', payload)}",
                                  status=status, payload=payload)
    return payload


def pair(base_url: str, code: str, device_label: str, *, settings: Optional[dict] = None,
         connect_activity: Optional[bool] = None, transparency_accepted: bool = False,
         timeout: float = DEFAULT_TIMEOUT, opener: Optional[Callable] = None) -> dict:
    """POST /luna/pair. Requires master opt-in AND transparency acceptance."""
    _require_opt_in(settings, connect_activity)
    accepted = bool(transparency_accepted)
    if isinstance(settings, dict) and settings.get("transparency_accepted"):
        accepted = True
    if not accepted:
        raise TransparencyRequired(
            "Transparency screen must be accepted before linking Luna to actiVIty."
        )
    status, payload = _request_json(
        base_url, "POST", "/luna/pair",
        body={"code": str(code or ""), "device_label": str(device_label or "Luna Desktop")},
        timeout=timeout, opener=opener,
    )
    if status != 200:
        raise ActivityClientError(f"/luna/pair returned HTTP {status}: {payload.get('error', payload)}",
                                  status=status, payload=payload)
    return payload


def unlink(base_url: str, token: str, *, settings: Optional[dict] = None,
           connect_activity: Optional[bool] = None, timeout: float = DEFAULT_TIMEOUT,
           opener: Optional[Callable] = None) -> dict:
    """POST /luna/unlink (Bearer token). Requires the master opt-in."""
    _require_opt_in(settings, connect_activity)
    status, payload = _request_json(
        base_url, "POST", "/luna/unlink", body={}, token=str(token or ""),
        timeout=timeout, opener=opener,
    )
    if status != 200:
        raise ActivityClientError(f"/luna/unlink returned HTTP {status}: {payload.get('error', payload)}",
                                  status=status, payload=payload)
    return payload


def fetch_assignments(base_url: str, token: str, *, settings: Optional[dict] = None,
                      connect_activity: Optional[bool] = None, timeout: float = DEFAULT_TIMEOUT,
                      opener: Optional[Callable] = None) -> dict:
    """GET /luna/assignments (Bearer token). Claimed tests only, server-side."""
    _require_opt_in(settings, connect_activity)
    status, payload = _request_json(
        base_url, "GET", "/luna/assignments", token=str(token or ""),
        timeout=timeout, opener=opener,
    )
    if status != 200:
        raise ActivityClientError(
            f"/luna/assignments returned HTTP {status}: {payload.get('error', payload)}",
            status=status, payload=payload)
    return payload


def upload_draft(base_url: str, token: str, draft_payload: dict, *, settings: Optional[dict] = None,
                 connect_activity: Optional[bool] = None, auto_retry: bool = False,
                 timeout: float = DEFAULT_TIMEOUT, opener: Optional[Callable] = None,
                 max_attempts: Optional[int] = None, backoff_seconds: float = 0.5,
                 sleep: Optional[Callable[[float], None]] = None) -> dict:
    """POST /luna/drafts (Bearer token).

    Returns a structured result instead of raising for server answers:
    ``{"ok": bool, "status": int, "payload": {...}, "error": str|None,
    "quarantined": bool, "pii_hits": {...}, "late": bool, "attempts": int}``.

    200/202 count as delivered (202 = late, awaiting Lead override).
    401/404/409/422 are returned, never retried. Transient network errors
    and 5xx responses are retried ONLY when ``auto_retry`` is True (the
    auto_send_runs opt-in); manual sends get exactly one attempt.
    """
    _require_opt_in(settings, connect_activity)
    if auto_retry and settings is not None and isinstance(settings, dict) \
            and not settings.get("auto_send_runs", False):
        # An explicit settings dict without the auto-send opt-in wins over a
        # stray auto_retry flag: retries exist only inside that opt-in.
        auto_retry = False
    attempts_cap = max_attempts if max_attempts is not None else (
        UPLOAD_MAX_ATTEMPTS_WITH_RETRY if auto_retry else 1)
    attempts_cap = max(1, int(attempts_cap))
    sleep_fn = sleep if sleep is not None else time.sleep
    attempts = 0
    last: dict[str, Any] = {"ok": False, "status": 0, "payload": {}, "error": "no_attempt",
                            "quarantined": False, "pii_hits": {}, "late": False, "attempts": 0}
    while attempts < attempts_cap:
        attempts += 1
        try:
            status, payload = _request_json(
                base_url, "POST", "/luna/drafts", body=dict(draft_payload or {}),
                token=str(token or ""), timeout=timeout, opener=opener)
        except ActivityNetworkError as error:
            last = {"ok": False, "status": 0, "payload": {}, "error": str(error),
                    "quarantined": False, "pii_hits": {}, "late": False, "attempts": attempts}
            if attempts < attempts_cap:
                sleep_fn(backoff_seconds * (2 ** (attempts - 1)))
                continue
            return last
        pii_hits = payload.get("pii_hits") or payload.get("pii_counts") or {}
        quarantined = bool(payload.get("quarantined"))
        late = bool(payload.get("late") or payload.get("awaiting_lead_override"))
        delivered = status in (200, 202) and not quarantined
        last = {"ok": delivered, "status": status, "payload": payload,
                "error": None if delivered else str(payload.get("error") or (
                    "quarantined" if quarantined else f"HTTP {status}")),
                "quarantined": quarantined, "pii_hits": pii_hits if isinstance(pii_hits, dict) else {},
                "late": late, "attempts": attempts}
        if delivered or status < 500:
            return last
        if attempts < attempts_cap:
            sleep_fn(backoff_seconds * (2 ** (attempts - 1)))
            continue
        return last
    return last
