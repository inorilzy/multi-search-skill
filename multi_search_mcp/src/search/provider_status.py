"""Summarize provider requests, independently of ranking and body retrieval."""
from __future__ import annotations

from ..state.key_state import (
    COOLDOWN, DISABLED, INVALID, QUOTA_EXHAUSTED, TRANSIENT_INVALID, BasicKeyManager, SQLiteKeyManager,
)
from ..state.operations import key_status
from ..support.auth import classify_error, row_kind
from ..support.models import ANSWER_SOURCES, is_empty_result


def unavailable_keys(source: str, provider: str, key_value, manager) -> list[dict]:
    """Explain the current pool only, not credentials left over from old configs."""
    configured = {item.key_id for item in BasicKeyManager().candidates(provider, key_value)}
    errors = {
        DISABLED: ("disabled", "manually disabled"),
        INVALID: ("invalid", "invalid"),
        TRANSIENT_INVALID: ("transient_invalid", "temporarily invalid"),
        COOLDOWN: ("rate_limit", "rate limit cooldown"),
        QUOTA_EXHAUSTED: ("quota_exhausted", "quota exhausted"),
    }
    blocked = set()
    recoveries = []
    rows = key_status(provider, store=manager.store) if isinstance(manager, SQLiteKeyManager) else []
    for row in rows:
        if row["key_id"] not in configured:
            continue
        status = DISABLED if row.get("manually_disabled") else row.get("status")
        if status not in errors:
            continue
        blocked.add(status)
        if status in {COOLDOWN, TRANSIENT_INVALID, QUOTA_EXHAUSTED}:
            field = "exhausted_until" if status == QUOTA_EXHAUSTED else "cooldown_until"
            if row.get(field):
                recoveries.append(row[field])
    message = "skipped: no usable API keys"
    if blocked:
        message += ": " + ", ".join(errors[status][1] for status in sorted(blocked))
    kind = errors[next(iter(blocked))][0] if len(blocked) == 1 else "key_unavailable"
    if recoveries:
        message += f"; retry at {min(recoveries)}"
    return [{"source": source, "error": message, "error_type": kind,
             **({"retry_at": min(recoveries)} if recoveries else {})}]


def search_failure(query: str, row: dict) -> dict:
    return {
        "query": query,
        "error": str(row["error"]),
        "error_type": classify_error(str(row["error"]), kind=row_kind(row)),
        **({"retry_at": row["retry_at"]} if row.get("retry_at") else {}),
    }


def query_provider_status(query_runs: list[tuple[str, list[dict]]]) -> list[dict]:
    """An answer is evidence of a request, never evidence of a webpage hit."""
    grouped: dict[str, list[tuple[str, dict]]] = {}
    for query, rows in query_runs:
        for row in rows:
            source = str(row.get("source") or "?").removesuffix("_answer")
            grouped.setdefault(source, []).append((query, row))
    output = []
    for source, rows in sorted(grouped.items()):
        hits = 0
        succeeded = False
        errors = []
        for query, row in rows:
            if row.get("error"):
                errors.append(search_failure(query, row))
            elif not row.get("notice"):
                succeeded = True
                if row.get("source") not in ANSWER_SOURCES and not is_empty_result(row) and row.get("url"):
                    hits += 1
        status = "partial" if succeeded and errors else "error" if errors else "ok"
        output.append({"source": source, "status": status, "raw_hits": hits, "errors": errors})
    return output
