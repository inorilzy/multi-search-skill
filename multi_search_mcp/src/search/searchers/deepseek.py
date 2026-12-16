"""DeepSeek's direct Web Search API (not the model's built-in search tool)."""
from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

from ...support.http import read_limited, urlopen_retry
from ...support.http_errors import http_error_row
from ...support.models import empty_result_row, error_row
from ...support.secrets import scrub_secrets
from ...support.url_security import UrlSecurityError, check_host_is_not_local, http_target


DEEPSEEK_SEARCH_URL = "https://api.deepseek.com/v1/tools/search"
DEEPSEEK_QUERY_MAX_CHARS = 128
DEEPSEEK_COUNT_MAX = 50
_SOURCE = "deepseek"

# https://api-docs.deepseek.com/zh-cn/guides/search/#错误
_HTTP_ERROR_KINDS = {
    400: "provider", 401: "invalid", 402: "quota_exhausted", 403: "provider",
    408: "timeout", 413: "provider", 429: "rate_limit", 504: "timeout",
}


class _RejectRedirect(urllib.request.BaseHandler):
    """The paid, authenticated POST must only reach the documented endpoint."""

    handler_order = 100  # ahead of the shared redirect handler

    def http_error_302(self, req, fp, code, msg, headers):
        fp.close()
        raise urllib.error.HTTPError(req.full_url, code, "unexpected redirect", None, None)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _safe_text(value, api_key: str) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip().replace(api_key, "<redacted>")
    return text.encode("utf-8", errors="replace").decode("utf-8")


def _result_row(item, api_key: str) -> dict | None:
    if not isinstance(item, dict):
        return None
    value = item.get("url")
    if not isinstance(value, str):
        return None
    # Do not return malformed or credential-bearing target links, even if a
    # proxy echoed the API key into a successful response.
    url = value.strip()
    if api_key in url or api_key in urllib.parse.unquote(url, errors="replace"):
        return None
    try:
        url.encode("utf-8")
        _, host, _ = http_target(url, label="DeepSeek result URL")
        check_host_is_not_local(host, label="DeepSeek result URL")
    except (UnicodeError, UrlSecurityError):
        return None
    snippet = _safe_text(item.get("snippet"), api_key)
    summary = _safe_text(item.get("summary"), api_key)
    description = summary or snippet
    row = {
        "source": _SOURCE,
        "title": _safe_text(item.get("title"), api_key),
        "url": url,
        "description": description,
        "content_kind": "excerpt" if description else "metadata",
    }
    if snippet:
        row["snippet"] = snippet
    if summary:
        row["summary"] = summary
    published = _safe_text(item.get("date"), api_key)
    if published:
        try:
            iso = published[:-1] + "+00:00" if published.endswith("Z") else published
            date = datetime.fromisoformat(iso)
            if date.tzinfo is not None:
                row["published_at"] = published
        except ValueError:
            pass
    score = item.get("rerank_score")
    if isinstance(score, (float, int)) and not isinstance(score, bool) and 0 <= score <= 3:
        # Fusion exposes this as provider_ranks[].native_score, not as a
        # locally reranked relevance score. Upstream order remains unchanged.
        row["score"] = score
    return row


def search_deepseek(
    query: str,
    api_key: str,
    count: int = 10,
    *,
    timeout: float = 20,
    deadline: float | None = None,
) -> list[dict]:
    """Return webpage evidence from the official direct search endpoint."""
    query = query.strip() if isinstance(query, str) else ""
    if not query:
        return [error_row(_SOURCE, "empty query", kind="target", origin="target")]
    if not isinstance(count, int) or isinstance(count, bool):
        return [error_row(_SOURCE, "count must be an integer", kind="target", origin="target")]
    api_key = api_key.strip() if isinstance(api_key, str) else ""
    if not api_key:
        return [error_row(_SOURCE, "missing API key", kind="invalid", origin="provider")]

    notices = []
    if len(query) > DEEPSEEK_QUERY_MAX_CHARS:
        query = query[:DEEPSEEK_QUERY_MAX_CHARS].rstrip()
        notices.append({
            "source": _SOURCE,
            "notice": f"query truncated to the provider limit ({DEEPSEEK_QUERY_MAX_CHARS} characters)",
        })

    payload = json.dumps({
        "query": query,
        "count": max(1, min(count, DEEPSEEK_COUNT_MAX)),
        "need_content": False,
    }).encode()
    req = urllib.request.Request(
        DEEPSEEK_SEARCH_URL,
        data=payload,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen_retry(req, timeout=timeout, deadline=deadline, extra_handlers=(_RejectRedirect(),)) as resp:
            data = json.loads(read_limited(resp))
    except urllib.error.HTTPError as exc:
        row = http_error_row(_SOURCE, exc, secret=api_key, kinds=_HTTP_ERROR_KINDS)
        if exc.code in {402, 429}:
            # No account IDs are available here to prove a fallback key has a
            # separate balance/QPS quota. Record the state, don't replay now.
            row["retryable"] = False
        if exc.code == 429:
            row.setdefault("retry_after", 1)
        return notices + [row]
    except (TimeoutError, urllib.error.URLError) as exc:
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        kind = "timeout" if isinstance(reason, TimeoutError) else "network"
        return notices + [error_row(_SOURCE, scrub_secrets(exc, api_key), kind=kind, origin="provider")]
    except (ValueError, OSError, http.client.HTTPException) as exc:
        return notices + [error_row(_SOURCE, scrub_secrets(exc, api_key), kind="error", origin="provider")]

    raw_results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(raw_results, list) or data.get("error"):
        return notices + [error_row(_SOURCE, "invalid response: expected a results array", kind="provider", origin="provider")]
    if not raw_results:
        return notices + [empty_result_row(_SOURCE)]
    results = [row for item in raw_results if (row := _result_row(item, api_key)) is not None]
    if not results:
        return notices + [error_row(_SOURCE, "invalid response: no valid result URLs", kind="provider", origin="provider")]
    skipped = len(raw_results) - len(results)
    if skipped:
        notices.append({"source": _SOURCE, "notice": f"Skipped {skipped} malformed result(s): invalid or missing URL"})
    return results + notices
