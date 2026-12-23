"""Resolve, inspect, and optionally verify the active Twitter/X cookie session."""
from __future__ import annotations

import asyncio
import os
import time
from typing import Any

from ..state.key_state import key_fingerprint
from ..state.keys import KeysError, _read_keys_file, default_keys_file
from ..support.auth import classify_error
from ..support.config import config_str
from ..support.models import ERROR_KIND_INVALID, ERROR_KIND_RATE_LIMIT
from .xkit import (
    TwitterCookiesMissing,
    _display_path,
    load_twitter_cookies,
    read_twitter_session,
    resolve_twitter_cookies_path,
    scrub_twitter_error,
    write_twitter_session,
)


DEFAULT_VERIFY_TIMEOUT = 20.0

_AUTH_EXCEPTION_NAMES = frozenset({
    "Unauthorized",
    "Forbidden",
    "AccountLocked",
    "AccountSuspended",
})
_AUTH_ERROR_PHRASES = (
    "could not authenticate",
    "bad authentication",
    "invalid or expired token",
    "expired token",
    "authentication failed",
)


def _status_payload(
    *,
    configured: bool,
    source: str,
    path_display: str | None = None,
    auth_token_fp: str | None = None,
    ct0_fp: str | None = None,
    screen_name: str | None = None,
    user_id: str | None = None,
    name: str | None = None,
    auth_token_expires_at: int | None = None,
    verified_at: int | None = None,
    status: str,
    error: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "configured": configured,
        "source": source,
        "path_display": path_display,
        "auth_token_fp": auth_token_fp,
        "ct0_fp": ct0_fp,
        "screen_name": screen_name,
        "user_id": user_id,
        "name": name,
        "auth_token_expires_at": auth_token_expires_at,
        "verified_at": verified_at,
        "status": status,
    }
    if error:
        payload["error"] = error
    return payload


def _resolve_cookie_source(config: dict) -> tuple[str, str | dict | None]:
    """Resolve the active Twitter cookies using env > settings > keys.json.

    keys.json may hold a path or, like search accepts, an inline cookie object.
    """
    env_path = os.environ.get("TWITTER_COOKIES_PATH", "").strip()
    if env_path:
        return "env", env_path

    setting_path = config_str(config, "twitter_cookies_path").strip()
    if setting_path:
        return "settings", setting_path

    keys_data = _read_keys_file(default_keys_file())
    raw = keys_data.get("twitter")
    if isinstance(raw, str) and not raw.strip():
        raw = None
    if not raw:
        raw = keys_data.get("twitter_cookies")
    if not raw:
        return "none", None
    if isinstance(raw, dict):
        return "keys_file", raw
    if not isinstance(raw, str):
        raise ValueError("keys.json twitter entry must be a cookie file path or cookie object")
    trimmed = raw.strip()
    if not trimmed:
        return "none", None
    return "keys_file", trimmed


def _is_auth_failure(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return False
    if type(exc).__name__ in _AUTH_EXCEPTION_NAMES:
        return True
    status_code = getattr(exc, "status_code", None)
    if status_code is None:
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
    if status_code in (401, 403):
        return True
    if status_code in (429, 500, 502, 503, 504):
        return False
    message = str(exc) or ""
    kind = classify_error(message)
    if kind == ERROR_KIND_RATE_LIMIT:
        return False
    if kind == ERROR_KIND_INVALID:
        return True
    lowered = message.lower()
    return any(phrase in lowered for phrase in _AUTH_ERROR_PHRASES)


def _verify_cookies(cookies: dict, *, timeout: float = DEFAULT_VERIFY_TIMEOUT) -> dict[str, str | None]:
    """Verify cookies once via xkit ``client.user()`` with a bounded timeout."""
    from xkit import Client  # type: ignore

    bounded = max(0.001, float(timeout))

    async def _run() -> Any:
        client = Client("en-US", timeout=bounded)
        try:
            client.set_cookies(cookies)
            return await asyncio.wait_for(client.user(), timeout=bounded)
        finally:
            await client.http.aclose()

    user = asyncio.run(_run())
    screen_name = getattr(user, "screen_name", None)
    user_id = getattr(user, "id", None)
    if not isinstance(screen_name, str) or not screen_name or user_id in (None, ""):
        raise ValueError("X returned an incomplete user profile")
    display_name = getattr(user, "name", None)
    return {
        "screen_name": screen_name,
        "user_id": str(user_id),
        "name": display_name if isinstance(display_name, str) else None,
    }


def twitter_session_status(
    config: dict | None = None,
    *,
    verify: bool = False,
    timeout: float = DEFAULT_VERIFY_TIMEOUT,
) -> dict[str, Any]:
    """Inspect current Twitter/X cookie status without exposing cookie values or full paths."""
    try:
        source, raw_path = _resolve_cookie_source(config or {})
    except KeysError as exc:
        return _status_payload(
            configured=False,
            source="none",
            status="error",
            error=scrub_twitter_error(exc),
        )
    except ValueError as exc:
        # Non-string keys.json twitter entry or invalid config value.
        source_label = "keys_file" if "keys.json" in str(exc) else "none"
        return _status_payload(
            configured=False,
            source=source_label,
            status="error",
            error=scrub_twitter_error(exc),
        )

    if source == "none" or not raw_path:
        return _status_payload(configured=False, source="none", status="missing")

    if isinstance(raw_path, dict):
        reference, path_display = raw_path, None
    else:
        reference = resolve_twitter_cookies_path(raw_path)
        path_display = _display_path(reference)

    try:
        cookies = load_twitter_cookies(reference)
    except TwitterCookiesMissing:
        return _status_payload(
            configured=False,
            source=source,
            path_display=path_display,
            status="missing",
        )
    except (ValueError, OSError) as exc:
        return _status_payload(
            configured=False,
            source=source,
            path_display=path_display,
            status="error",
            error=scrub_twitter_error(exc),
        )

    auth_token_fp = key_fingerprint(cookies["auth_token"])
    ct0_fp = key_fingerprint(cookies["ct0"])

    metadata = read_twitter_session()
    metadata_matches = (
        isinstance(metadata, dict)
        and metadata.get("auth_token_fp") == auth_token_fp
        and metadata.get("ct0_fp") == ct0_fp
    )
    screen_name = metadata.get("screen_name") if metadata_matches else None
    user_id = metadata.get("user_id") if metadata_matches else None
    name = metadata.get("name") if metadata_matches else None
    expires_at = metadata.get("auth_token_expires_at") if metadata_matches else None
    verified_at = metadata.get("verified_at") if metadata_matches else None
    cached_status = metadata.get("status") if metadata_matches else None
    status = cached_status if cached_status in {"valid", "invalid", "unverified"} else "unverified"

    if not verify:
        return _status_payload(
            configured=True,
            source=source,
            path_display=path_display,
            auth_token_fp=auth_token_fp,
            ct0_fp=ct0_fp,
            screen_name=screen_name,
            user_id=user_id,
            name=name,
            auth_token_expires_at=expires_at,
            verified_at=verified_at,
            status=status,
        )

    try:
        account = _verify_cookies(cookies, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - verify boundary scrubs and classifies errors
        scrubbed = scrub_twitter_error(exc, cookies)
        if _is_auth_failure(exc):
            now = int(time.time())
            write_twitter_session({
                "source": source,
                "screen_name": screen_name,
                "user_id": user_id,
                "name": name,
                "verified_at": now,
                "status": "invalid",
                "auth_token_fp": auth_token_fp,
                "ct0_fp": ct0_fp,
                "auth_token_expires_at": expires_at,
            })
            return _status_payload(
                configured=True,
                source=source,
                path_display=path_display,
                auth_token_fp=auth_token_fp,
                ct0_fp=ct0_fp,
                screen_name=screen_name,
                user_id=user_id,
                name=name,
                auth_token_expires_at=expires_at,
                verified_at=now,
                status="invalid",
                error=scrubbed,
            )
        # Transient/rate-limit/network errors must not overwrite stored session status.
        return _status_payload(
            configured=True,
            source=source,
            path_display=path_display,
            auth_token_fp=auth_token_fp,
            ct0_fp=ct0_fp,
            screen_name=screen_name,
            user_id=user_id,
            name=name,
            auth_token_expires_at=expires_at,
            verified_at=verified_at,
            status="error",
            error=scrubbed,
        )

    now = int(time.time())
    write_twitter_session({
        "source": source,
        "screen_name": account["screen_name"],
        "user_id": account["user_id"],
        "name": account["name"],
        "verified_at": now,
        "status": "valid",
        "auth_token_fp": auth_token_fp,
        "ct0_fp": ct0_fp,
        "auth_token_expires_at": expires_at,
    })
    return _status_payload(
        configured=True,
        source=source,
        path_display=path_display,
        auth_token_fp=auth_token_fp,
        ct0_fp=ct0_fp,
        screen_name=account["screen_name"],
        user_id=account["user_id"],
        name=account["name"],
        auth_token_expires_at=expires_at,
        verified_at=now,
        status="valid",
    )
