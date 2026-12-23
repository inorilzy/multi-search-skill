"""Error redaction helpers for search orchestration."""
from __future__ import annotations

from ..support.secrets import scrub_secrets


def scrub_error_text(value: str, secrets) -> str:
    """Redact secrets from search/fetch errors without shortening short messages."""
    return scrub_secrets(value, secrets, limit=max(len(value), 2000))


def reraise_scrubbed(exc: Exception, secrets) -> None:
    """Re-raise ``exc`` with redacted message text when redaction changes it."""
    original = str(exc)
    scrubbed = scrub_error_text(original, secrets)
    if scrubbed != original:
        try:
            raise type(exc)(scrubbed) from None
        except TypeError:
            raise RuntimeError(scrubbed) from None
    raise


def scrub_error_rows(rows, secrets) -> None:
    """Redact string ``error`` fields in place for a sequence of error rows."""
    for row in rows or ():
        if isinstance(row, dict) and isinstance(row.get("error"), str):
            original = row["error"]
            scrubbed = scrub_error_text(original, secrets)
            if scrubbed != original:
                row["error"] = scrubbed


def scrub_search_response_errors(response: dict, secrets) -> None:
    """Redact provider and query error messages in a search response in place."""
    scrub_error_rows(response.get("errors"), secrets)
    for status_row in response.get("provider_status") or ():
        if isinstance(status_row, dict):
            scrub_error_rows(status_row.get("errors"), secrets)
    diagnostics = response.get("diagnostics")
    if isinstance(diagnostics, dict):
        if diagnostics.get("provider_failures") is not response.get("errors"):
            scrub_error_rows(diagnostics.get("provider_failures"), secrets)
        for query_failure in diagnostics.get("query_failures") or ():
            if isinstance(query_failure, dict):
                scrub_error_rows(query_failure.get("errors"), secrets)
