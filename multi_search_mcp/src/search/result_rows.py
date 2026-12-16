"""Apply per-query URL constraints before retry merging, fusion and body selection."""
from __future__ import annotations

import re

from ..support.models import ANSWER_SOURCES, as_dict, is_empty_result
from ..support.url_security import http_target, normalize_http_host
from ..support.urlutil import is_valid_result_url
from .notices import notice_row


def site_host(query: str) -> str | None:
    """Only a single, standalone, positive site:host is unambiguous.

    Do not reinterpret boolean combinations, quoted examples, path prefixes
    or exclusions. Each expansion is a separate query with its own scope.
    """
    if query.lower().count("site:") != 1 or re.search(r"(?<!\S)(?:OR|NOT)(?!\S)|[|()]", query, re.I):
        return None
    match = re.search(r"(?<!\S)site:([\w.-]+)(?!\S)", query, re.I)
    if not match or query[:match.start()].count('"') % 2:
        return None
    try:
        host = normalize_http_host(match[1])
    except ValueError:
        return None
    return host if "." in host else None


def checked_rows(source: str, rows: list, site: str | None) -> list[dict]:
    """Keep diagnostic/answer rows separate; never echo malformed provider data."""
    output = []
    malformed = outside = 0
    for raw in rows:
        try:
            row = as_dict(raw)
        except (TypeError, ValueError):
            malformed += 1
            continue
        if not isinstance(row, dict) or not isinstance(row.get("source"), str):
            malformed += 1
            continue
        if row.get("error") or is_empty_result(row) or row.get("source") in ANSWER_SOURCES:
            output.append(row)
            continue
        if row.get("notice") and not row.get("url"):
            output.append(row)
            continue
        url = row.get("url")
        if not is_valid_result_url(url):
            malformed += 1
            continue
        if site:
            _, host, _ = http_target(url)
            if host != site and not host.endswith("." + site):
                outside += 1
                continue
        output.append(row)
    if malformed:
        output.append(notice_row(source, f"Skipped {malformed} malformed result(s): invalid or missing URL"))
    if outside:
        output.append(notice_row(source, f"Skipped {outside} result(s) outside site:{site}"))
    return output
