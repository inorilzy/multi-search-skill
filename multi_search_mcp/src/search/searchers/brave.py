"""Brave Search API."""
import json
import logging
import math
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from ...plugins.quota_record import record_quota
from ...support.http import decompress_limited, read_limited, urlopen_retry
from ...support.http_errors import http_error_row
from ...support.query_limits import limit_query
from ...support.secrets import scrub_secrets

# docs/brave/api-reference-web-search.md: q <= 600 chars and 75 words.
BRAVE_QUERY_MAX_CHARS = 600
BRAVE_QUERY_MAX_WORDS = 75
# https://api-dashboard.search.brave.com/documentation/guides/authentication
_BRAVE_HTTP_ERROR_KINDS = {401: "invalid", 403: "provider", 422: "provider", 429: "rate_limit"}
_INVALID_CODES = {
    (422, "SUBSCRIPTION_TOKEN_INVALID"), (403, "SUBSCRIPTION_TOKEN_INACTIVE"),
    (403, "SUBSCRIPTION_TOKEN_DEACTIVATED"), (403, "API_KEY_EXPIRED"),
}
_SCOPE_CODES = {"API_KEY_NOT_GRANTED", "API_KEY_PLAN_INACTIVE"}

logger = logging.getLogger(__name__)


def _header_value(headers, name: str):
    """Read a response header from urllib or a plain mapping, case-insensitively."""
    if headers is None:
        return None
    try:
        value = headers.get(name)
        if value is not None:
            return value
        for key, candidate in headers.items():
            if str(key).lower() == name.lower():
                return candidate
    except (AttributeError, TypeError):
        return None
    return None


def _window_value(headers, field: str, index: int) -> int | None:
    """Per-second, monthly, then optional organization per-second values."""
    value = _header_value(headers, f"X-RateLimit-{field}")
    if not isinstance(value, str):
        return None
    try:
        number = float(value.split(",")[index])
        return math.ceil(number) if number >= 0 and math.isfinite(number) else None
    except (IndexError, ValueError):
        return None


def _monthly_wait(headers) -> int:
    reset = _window_value(headers, "Reset", 1)
    if reset and reset <= 31 * 86400:
        return reset
    # Missing, malformed or implausible hints must not send us back to the
    # per-second reset for a monthly quota.
    now = datetime.now(timezone.utc)
    next_month = (now.replace(day=28) + timedelta(days=4)).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0,
    )
    return math.ceil((next_month - now).total_seconds())


def _brave_error_row(exc: urllib.error.HTTPError, api_key: str) -> dict:
    """Use the error code first; older 429s may have only window headers.

    https://api-dashboard.search.brave.com/documentation/guides/rate-limiting
    """
    headers = exc.headers
    code = ""

    def refine(status, data, _detail):
        nonlocal code
        if isinstance(data, dict):
            error = data.get("error")
            value = error.get("code") if isinstance(error, dict) else data.get("code", error)
            code = value.strip().upper() if isinstance(value, str) else ""
        if (status, code) in _INVALID_CODES:
            return "invalid"
        if status == 402 and code in {"CREDIT_EXHAUSTED", "USAGE_LIMIT_EXCEEDED"}:
            return "quota_exhausted"
        if status == 429:
            # A monthly limit of zero means *unlimited*, even with zero remaining.
            limit = _window_value(headers, "Limit", 1)
            remaining = _window_value(headers, "Remaining", 1)
            # On partial legacy headers, infer a monthly refusal only if the
            # per-second windows still have capacity.
            capped = bool(limit)
            if limit is None and remaining == 0:
                capped = (_window_value(headers, "Remaining", 0) or 0) > 0 and (
                    _window_value(headers, "Remaining", 2) != 0
                )
            if code == "QUOTA_LIMITED" or (code != "RATE_LIMITED" and capped and remaining == 0):
                return "quota_exhausted"
        return None

    row = http_error_row("brave", exc, secret=api_key, kinds=_BRAVE_HTTP_ERROR_KINDS, refine=refine)
    if exc.code == 403 and code in _SCOPE_CODES:
        # Another key may have this grant. Do not strike a valid credential.
        row["retryable"] = True
    elif row["kind"] == "quota_exhausted" and code != "CREDIT_EXHAUSTED":
        row["retry_after"] = _monthly_wait(headers)
    elif row["kind"] == "rate_limit" and "retry_after" not in row:
        wait = _window_value(headers, "Reset", 0)
        if _window_value(headers, "Remaining", 2) == 0:
            wait = max(wait or 0, _window_value(headers, "Reset", 2) or 0)
        if wait is not None or code == "RATE_LIMITED":
            row["retry_after"] = max(1, wait or 0)
    return row


def _record_brave_quota(api_key: str, headers) -> None:
    """Persist the monthly quota advertised by a successful response."""
    try:
        remaining = _window_value(headers, "Remaining", 1)
        limit = _window_value(headers, "Limit", 1)
        reset = _window_value(headers, "Reset", 1)
        if remaining is None or limit is None:
            return
        resets_at = None
        if reset is not None:
            # The reset value is seconds until the monthly window resets.
            resets_at = (datetime.now(timezone.utc) + timedelta(seconds=max(0, reset))).isoformat()
        if limit == 0:
            # The prepaid credit plan has no monthly request cap; see plugins/builtin/brave.py.
            # This search is counted only after it returns, so add it here.
            from ...plugins.builtin.brave import credit_fields

            per_second = _window_value(headers, "Limit", 0)
            fields = credit_fields(per_second, resets_at, extra_calls=1)
        else:
            fields = {"remaining": remaining, "limit": limit, "unit": "requests", "period": "month"}
            if resets_at:
                fields["resets_at"] = resets_at
        record_quota("brave", api_key, fields)
    except Exception:  # noqa: BLE001 - quota observation must never affect search
        logger.debug("failed to read Brave quota headers", exc_info=True)


def search_brave(
    query: str,
    api_key: str,
    count: int = 10,
    timeout: float = 15,
    search_depth: str = "normal",
    deadline: float | None = None,
) -> list:
    """Call Brave Search API.
    Uses extra_snippets=true: returns up to 5 additional excerpts per result (free, no extra cost).
    """
    query, notes = limit_query(
        "brave", query, max_chars=BRAVE_QUERY_MAX_CHARS, max_words=BRAVE_QUERY_MAX_WORDS,
    )
    depth = (search_depth or "normal").lower()
    extra_snippets = "false" if depth == "fast" else "true"
    url = (
        "https://api.search.brave.com/res/v1/web/search?"
        + urllib.parse.urlencode({"q": query, "count": count, "extra_snippets": extra_snippets})
    )
    req = urllib.request.Request(
        url,
        headers={
            "X-Subscription-Token": api_key,
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        },
    )
    try:
        with urlopen_retry(req, timeout=timeout, deadline=deadline) as resp:
            raw = read_limited(resp)
            if (resp.headers.get("Content-Encoding") or "").strip().lower() == "gzip":
                raw = decompress_limited(raw, "gzip")
            data = json.loads(raw)
            response_headers = resp.headers
    except urllib.error.HTTPError as e:
        return notes + [_brave_error_row(e, api_key)]
    except Exception as e:
        return notes + [{"source": "brave", "error": scrub_secrets(e, api_key)}]

    _record_brave_quota(api_key, response_headers)

    results = []
    for item in data.get("web", {}).get("results", []):
        desc = item.get("description", "")
        extras = item.get("extra_snippets") or []
        if extras:
            extra_text = " · ".join(s for s in extras if s and s not in desc)
            if extra_text:
                desc = f"{desc} · {extra_text}" if desc else extra_text
        content_kind = "excerpt" if desc else "metadata"
        row = {
            "source": "brave",
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "description": desc,
            "content_kind": content_kind,
            "search_depth": depth,
            "extra_snippets": extra_snippets == "true",
        }
        published_at = item.get("page_age")
        if isinstance(published_at, str) and published_at:
            row["published_at"] = published_at
        results.append(row)
    return results + notes
