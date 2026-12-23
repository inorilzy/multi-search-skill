"""Site-to-scraper preference memory for scrape backend ordering."""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse, urlsplit, urlunsplit

from ..support.backends import backend_provider
from ..support.secrets import scrub_secrets
from .state_store import StateStore


# Scrape-attempt history is diagnostic only. Keep it bounded so a long-lived
# profile cannot accumulate tokens embedded in URLs or raw provider errors.
ATTEMPT_TTL = timedelta(days=30)
MAX_ATTEMPTS_PER_SITE = 200
MAX_ATTEMPTS_TOTAL = 5000

_GITHUB_CATEGORY_KEYS = frozenset({
    "github.com/repo",
    "github.com/issues",
    "github.com/pull",
    "github.com/discussions",
})
# Match url_security.normalize_http_host label contract (ASCII lowercase,
# alphanumeric, underscore or hyphen, never leading/trailing hyphen).
_HOST_LABEL_RE = re.compile(r"^[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?$")


def _canonical_ipv6(value: str) -> str | None:
    """Return lowercase RFC 5952 bare IPv6 text, rejecting brackets and scope IDs."""
    if not value or "[" in value or "]" in value or "%" in value:
        return None
    try:
        address = ipaddress.IPv6Address(value)
    except ValueError:
        return None
    if address.scope_id is not None:
        return None
    # Older Python releases use hex for the last two mapped IPv6 groups.
    if address.ipv4_mapped is not None:
        return f"::ffff:{address.ipv4_mapped}"
    return address.compressed


def _is_valid_hostname(host: str) -> bool:
    if not host or len(host) > 253:
        return False
    return all(
        1 <= len(label) <= 63 and _HOST_LABEL_RE.match(label)
        for label in host.split(".")
    )


def _canonical_host(host: str) -> str:
    cleaned = host.lower().removesuffix(".")
    if not cleaned:
        raise ValueError(f"invalid site key: {host!r}")
    if ":" in cleaned:
        ipv6 = _canonical_ipv6(cleaned)
        if ipv6 is None:
            raise ValueError(f"invalid IPv6 site key: {host!r}")
        return ipv6
    if cleaned.startswith("www."):
        cleaned = cleaned[4:]
    if not _is_valid_hostname(cleaned):
        raise ValueError(f"invalid site key: {host!r}")
    return cleaned


def _stored_url(url: str) -> str:
    """Persist origin only; userinfo, path, query and fragment can all be secrets."""
    try:
        parts = urlsplit(str(url))
    except ValueError:
        return ""
    if not parts.scheme or not parts.netloc:
        return ""
    host = parts.hostname or ""
    if not host or parts.scheme.lower() not in {"http", "https"}:
        return ""
    host = "[" + host + "]" if ":" in host else host
    return urlunsplit((parts.scheme.lower(), host.lower(), "/", "", ""))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def site_key(url: str) -> str:
    parsed = urlparse(str(url))
    raw_host = (parsed.hostname or "").lower().removesuffix(".")
    if not raw_host:
        return "unknown"
    if ":" in raw_host:
        ipv6 = _canonical_ipv6(raw_host)
        if ipv6 is None:
            raise ValueError(f"invalid IPv6 site key: {raw_host!r}")
        return ipv6
    host = raw_host
    if host.startswith("www."):
        host = host[4:]
    path_parts = [part for part in parsed.path.split("/") if part]
    if host == "github.com" and len(path_parts) >= 2:
        if len(path_parts) >= 3 and path_parts[2] in {"issues", "pull", "discussions"}:
            return f"github.com/{path_parts[2]}"
        return "github.com/repo"
    if host == "zhihu.com" or host.endswith(".zhihu.com"):
        return "zhihu.com"
    return host or "unknown"


def normalize_site_key(value: str | None) -> str:
    """Return the canonical key for a URL, bare host, bare IPv6, or GitHub category key.

    ``site_key`` needs a full URL, while the ``site`` commands also accept the
    keys printed by ``site stats`` (bare IPv6 or the four GitHub category keys).
    Arbitrary paths, bare ports, bracketed literals, scope IDs and malformed
    hostnames are rejected with ``ValueError``.
    """
    text = str(value or "").strip()
    if not text:
        return "unknown"
    if any(ord(char) < 32 or ord(char) == 127 for char in text):
        raise ValueError(f"invalid site key: {value!r}")
    if "://" in text:
        key = site_key(text)
        if key in _GITHUB_CATEGORY_KEYS or key == "unknown":
            return key
        return _canonical_host(key)
    if "/" in text:
        candidate = text.lower()
        if candidate in _GITHUB_CATEGORY_KEYS:
            return candidate
        raise ValueError(f"invalid site key: {value!r}")
    return _canonical_host(text)


@dataclass
class ScrapeAttempt:
    url: str
    scraper: str
    success: bool
    content_length: int = 0
    error_type: str = ""
    error_message: str = ""
    elapsed_ms: int | None = None
    error_origin: str = ""


class SiteScraperMemory:
    def __init__(self, store: StateStore | None = None, min_success_chars: int = 300):
        self.store = store or StateStore()
        # Kept in the signature for existing callers; a short page that the
        # scraper returned successfully is a success, not a failure.
        self.min_success_chars = min_success_chars
        self._updates: list[dict] = []
        self._sanitize_history()

    def _history_is_sanitized(self) -> bool:
        with self.store.connect() as conn:
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='privacy_migrations'"
            ).fetchone():
                return False
            return (
                conn.execute(
                    "SELECT 1 FROM privacy_migrations WHERE name='site-origin-v1'"
                ).fetchone()
                is not None
            )

    def _sanitize_history(self) -> None:
        # Independent data-migration marker: no state schema version change.
        # Raw historical diagnostics are deliberately discarded; aggregate
        # counts, site keys, pins and cooldowns are retained unchanged.
        # Read-only fast path avoids taking a write lock on every open once
        # the marker is present; re-check inside BEGIN IMMEDIATE so concurrent
        # opens on an unmigrated DB still execute the migration exactly once.
        if self._history_is_sanitized():
            return
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("CREATE TABLE IF NOT EXISTS privacy_migrations (name TEXT PRIMARY KEY)")
            if conn.execute("SELECT 1 FROM privacy_migrations WHERE name='site-origin-v1'").fetchone():
                return
            for row in conn.execute("SELECT id,url FROM scrape_attempts").fetchall():
                conn.execute("UPDATE scrape_attempts SET url=?,error_message='' WHERE id=?", (_stored_url(row["url"]), row["id"]))
            for row in conn.execute("SELECT site,scraper,sample_url FROM site_scraper_stats").fetchall():
                conn.execute("UPDATE site_scraper_stats SET sample_url=?,last_error_message='' WHERE site=? AND scraper=?", (_stored_url(row["sample_url"] or ""), row["site"], row["scraper"]))
            conn.execute("DELETE FROM scrape_attempts WHERE created_at < ?", (_iso(_now() - ATTEMPT_TTL),))
            conn.execute("DELETE FROM scrape_attempts WHERE id NOT IN (SELECT id FROM scrape_attempts ORDER BY id DESC LIMIT ?)", (MAX_ATTEMPTS_TOTAL,))
            conn.execute("INSERT INTO privacy_migrations VALUES ('site-origin-v1')")

    def reorder_backends(self, url: str, backends: list[str] | tuple[str, ...]) -> list[str]:
        original = list(backends)
        site = site_key(url)
        rows = self.store.rows(
            "SELECT * FROM site_scraper_stats WHERE site = ?",
            (site,),
        )
        by_scraper = {row["scraper"]: row for row in rows}
        now = _now()

        def rank(scraper: str) -> tuple:
            # Pins and cooldowns recorded before the chain was split into
            # channels are keyed by the provider name and still apply. Resolve
            # pin/priority and cooldown separately so an ordinary channel
            # history row cannot shadow a legacy provider pin or cooldown, while
            # an explicit channel pin overrides the provider pin's priority.
            channel_row = by_scraper.get(scraper)
            provider = backend_provider(scraper)
            provider_row = by_scraper.get(provider) if provider != scraper else None
            original_index = original.index(scraper)
            # The user-configured chain is the baseline order. Site memory only
            # lifts manual pins and demotes cooling backends; success/failure
            # counts still accumulate but never reorder the chain.
            pin_row = (
                channel_row
                if channel_row and channel_row.get("manually_pinned")
                else provider_row
                if provider_row and provider_row.get("manually_pinned")
                else None
            )
            if pin_row is not None:
                manual_priority = pin_row.get("manual_priority")
                priority = int(manual_priority) if manual_priority is not None else 0
                return (0, priority, original_index)
            cooling = any(
                row and (cooldown := _parse_iso(row.get("cooldown_until"))) and cooldown > now
                for row in (channel_row, provider_row)
            )
            return (2 if cooling else 1, original_index)

        return sorted(original, key=rank)

    def record_attempt(self, attempt: ScrapeAttempt) -> None:
        site = site_key(attempt.url)
        now = _iso()
        stored_url = _stored_url(attempt.url)
        error_type = (
            str(attempt.error_type or "").strip().lower()
            or classify_scrape_error(attempt.error_message)
        )
        error_origin = str(attempt.error_origin or _inferred_error_origin(error_type)).strip().lower()
        error_message = scrub_secrets(attempt.error_message) if attempt.error_message else ""
        # A short page that was fetched successfully is still a success; the
        # length is diagnostic, never a target-site failure.
        success = bool(attempt.success)
        cooldown_until = (
            _iso(_now() + timedelta(hours=1))
            if not success and error_origin == "target"
            else None
        )
        # One attempt writes its history row, aggregate counters and cooldown
        # as a unit so concurrent readers never observe a half-written attempt.
        with self.store.transaction():
            self.store.execute(
                """
                INSERT INTO scrape_attempts (
                    url, site, scraper, success, content_length, error_type,
                    error_message, elapsed_ms, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    stored_url, site, attempt.scraper, 1 if success else 0,
                    attempt.content_length, error_type, error_message,
                    attempt.elapsed_ms, now,
                ),
            )
            self._ensure_row(site, attempt.scraper)
            if success:
                self.store.execute(
                    """
                    UPDATE site_scraper_stats
                    SET success_count = success_count + 1,
                        avg_content_length = CASE
                          WHEN avg_content_length IS NULL THEN ?
                          ELSE CAST(((avg_content_length * success_count) + ?) / (success_count + 1) AS INTEGER)
                        END,
                        last_success_at = ?, last_error_type = NULL, last_error_message = NULL,
                        cooldown_until = NULL, sample_url = ?, updated_at = ?
                    WHERE site = ? AND scraper = ?
                    """,
                    (attempt.content_length, attempt.content_length, now, stored_url, now, site, attempt.scraper),
                )
            else:
                failure_col = "failure_count"
                if error_type == "blocked":
                    failure_col = "blocked_count"
                elif error_type in {"timeout", "deadline"}:
                    failure_col = "timeout_count"
                self.store.execute(
                    f"""
                    UPDATE site_scraper_stats
                    SET {failure_col} = {failure_col} + 1,
                        last_failure_at = ?, last_error_type = ?, last_error_message = ?,
                        cooldown_until = COALESCE(?, cooldown_until), sample_url = ?, updated_at = ?
                    WHERE site = ? AND scraper = ?
                    """,
                    (now, error_type, error_message, cooldown_until, stored_url, now, site, attempt.scraper),
                )
            self._prune_attempts(site, now)
        self._updates.append({
            "site": site,
            "scraper": attempt.scraper,
            "success": success,
            "content_length": attempt.content_length,
            "error_type": "" if success else error_type,
        })

    def _prune_attempts(self, site: str, now: str) -> None:
        """Bound diagnostic history by age and per-site row count."""
        cutoff = _iso(_now() - ATTEMPT_TTL)
        with self.store.connect() as conn:
            conn.execute("DELETE FROM scrape_attempts WHERE created_at < ?", (cutoff,))
            conn.execute("DELETE FROM scrape_attempts WHERE id NOT IN (SELECT id FROM scrape_attempts ORDER BY id DESC LIMIT ?)", (MAX_ATTEMPTS_TOTAL,))
            conn.execute(
                """
                DELETE FROM scrape_attempts
                WHERE site = ? AND id NOT IN (
                  SELECT id FROM scrape_attempts WHERE site = ?
                  ORDER BY id DESC LIMIT ?
                )
                """,
                (site, site, MAX_ATTEMPTS_PER_SITE),
            )

    def stats(self, site: str | None = None) -> list[dict]:
        if site:
            site = normalize_site_key(site)
            return self.store.rows(
                "SELECT * FROM site_scraper_stats WHERE site = ? ORDER BY manually_pinned DESC, success_count DESC, scraper",
                (site,),
            )
        return self.store.rows(
            "SELECT * FROM site_scraper_stats ORDER BY site, manually_pinned DESC, success_count DESC, scraper"
        )

    def set_preference(self, site: str, scraper: str, priority: int | None = None, note: str | None = None) -> None:
        site = normalize_site_key(site)
        self._ensure_row(site, scraper)
        now = _iso()
        self.store.execute(
            """
            UPDATE site_scraper_stats
            SET manually_pinned = 1, manual_priority = ?, last_error_message = COALESCE(?, last_error_message), updated_at = ?
            WHERE site = ? AND scraper = ?
            """,
            (priority if priority is not None else 0, note, now, site, scraper),
        )

    def reset(self, site: str | None = None) -> int:
        if site:
            site = normalize_site_key(site)
            with self.store.connect() as conn:
                cur = conn.execute("DELETE FROM site_scraper_stats WHERE site = ?", (site,))
                conn.execute("DELETE FROM scrape_attempts WHERE site = ?", (site,))
                return int(cur.rowcount or 0)
        with self.store.connect() as conn:
            cur = conn.execute("DELETE FROM site_scraper_stats")
            conn.execute("DELETE FROM scrape_attempts")
            return int(cur.rowcount or 0)

    def consume_updates(self) -> list[dict]:
        updates = list(self._updates)
        self._updates.clear()
        return updates

    def _ensure_row(self, site: str, scraper: str) -> None:
        now = _iso()
        self.store.execute(
            """
            INSERT OR IGNORE INTO site_scraper_stats (
                site, scraper, created_at, updated_at
            ) VALUES (?, ?, ?, ?)
            """,
            (site, scraper, now, now),
        )


def _inferred_error_origin(error_type: str) -> str:
    """Origin for message-only attempts that predate structured metadata.

    Blocked pages and target timeouts are the two legacy site-memory failure
    classes; provider/auth/batch-deadline failures must not cool down a site.
    """
    return "target" if error_type in {"blocked", "timeout"} else ""


_HTTP_401_RE = re.compile(r"\b(?:http(?: status)?\s*)?401\b")
_AUTH_WORDS = (
    "login", "sign in", "unauthorized", "authentication", "authenticate",
    "api key", "apikey",
)


def classify_scrape_error(message: str) -> str:
    text = str(message or "").lower()
    if "scrape deadline exceeded" in text or "scrape url deadline exceeded" in text:
        # The whole-batch budget ran out before this backend could work; it is
        # not evidence that the target site blocks or times out.
        return "deadline"
    if _HTTP_401_RE.search(text) and any(word in text for word in _AUTH_WORDS):
        # Provider APIs answer 401 with wording such as "login required";
        # that is a credential problem, not the target site's login wall.
        return "auth"
    if "blocked" in text or "login" in text or "captcha" in text or "荒原" in text:
        return "blocked"
    if "timeout" in text or "deadline" in text:
        return "timeout"
    if "rate limit" in text or "429" in text:
        return "rate_limit"
    return "error"
