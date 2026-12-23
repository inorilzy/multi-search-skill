"""URL scraping with platform domain dispatch and generic page backends.

A scrape call is described by :class:`ScrapeContext`: it carries the credential
pool, deadline, site memory and per-call options. ``scrape_url_smart`` still
accepts the historical keyword arguments so callers that predate the context keep
working while the tree migrates.
"""
from __future__ import annotations

import re
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..plugins.base import ScrapeBackendSpec
from ..plugins.registry import builtin_scrape_backends, get_plugin, platform_scraper_for
from ..plugins.usage_store import record_call
from ..state.key_state import KeyCandidate, _now, key_fingerprint, key_id_for
from ..state.site_memory import ScrapeAttempt
from ..support import debug_log
from ..support.auth import is_key_retryable_error
from ..support.backends import (
    ACCEPTED_BACKENDS,
    KNOWN_BACKENDS,
    backend_provider,
)
from ..support.models import normalize_scrape_result
from ..support.url_security import (
    UrlSecurityError,
    validate_http_host,
    validate_scrape_url,
)
from .scrapers import _DEFAULT_SCRAPE_TIMEOUT_SECONDS
from .scrapers.exa import scrape_url_exa
from .scrapers.firecrawl import scrape_url_firecrawl
from .scrapers.jina import (
    jina_anonymous_cooling_down,
    scrape_url_jina,
)
from .scrapers.tavily import scrape_url_tavily
from .url_classify import is_zhihu_blocked_text, is_zhihu_url


# Backwards-compatible module aliases: the anonymous Jina cooldown is patched
# by existing tests through this module, so keep the historical private names
# bound here while importing only the public scraper API.
_jina_anonymous_cooling_down = jina_anonymous_cooling_down

# Rate-limit metadata emitted by the scrapers; the credential classifier reads
# the shared ``kind`` taxonomy once it lands.
_ERROR_KIND_RATE_LIMIT = "rate_limit"

# The scrapers' shared HTTP error text format: ``HTTP <code>: <detail>``.
_HTTP_STATUS_RE = re.compile(r"\bhttp(?: status)?\s*(\d{3})\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Backend metadata comes from provider plugins. Dispatch implementations stay
# here so historical scraper monkeypatches continue to affect every channel.
# ---------------------------------------------------------------------------


_SCRAPE_BACKENDS: tuple[ScrapeBackendSpec, ...] = builtin_scrape_backends()

# Historical single names stay valid with their original combined behavior,
# so saved chains keep working until the user re-saves them as channels:
# ``jina`` tries anonymous then (on block/5xx/timeout/rate limit) its keys;
# ``firecrawl`` uses its keys, and anonymous only when none is configured.
_LEGACY_SPECS: tuple[ScrapeBackendSpec, ...] = builtin_scrape_backends(legacy=True)
assert tuple(spec.name for spec in _SCRAPE_BACKENDS) == KNOWN_BACKENDS
_BACKEND_BY_NAME = {spec.name: spec for spec in _SCRAPE_BACKENDS + _LEGACY_SPECS}
assert tuple(_BACKEND_BY_NAME) == ACCEPTED_BACKENDS
# Backends that require a configured key. Used to distinguish "no key
# configured" from "backend unknown" when a caller forces an explicit list.
KEYED_BACKENDS = tuple(spec.name for spec in _SCRAPE_BACKENDS if spec.key_required)
# Every generic backend is a third-party service that fetches the URL from its
# own network; only these may skip the local DNS preflight.
DELEGATED_BACKENDS = ACCEPTED_BACKENDS


DEFAULT_SCRAPE_POLICY = {
    "name": "default",
    "backends": KNOWN_BACKENDS,
    "jina": {},
    "tavily": {},
    "blocked": None,
}

SCRAPE_POLICIES = (
    {
        "name": "zhihu",
        "match": is_zhihu_url,
        "jina": {"respond_with": "text"},
        "tavily": {"content_format": "text"},
        "blocked": is_zhihu_blocked_text,
    },
)


def _resolve_scrape_policy(url: str, backends: list[str] | tuple[str, ...] | None = None) -> dict:
    """Return the scrape policy for *url*, keeping default markdown behavior unless overridden."""
    enabled = list(backends or DEFAULT_SCRAPE_POLICY["backends"])
    policy = {
        "name": DEFAULT_SCRAPE_POLICY["name"],
        "backends": enabled,
        "jina": dict(DEFAULT_SCRAPE_POLICY["jina"]),
        "tavily": dict(DEFAULT_SCRAPE_POLICY["tavily"]),
        "blocked": DEFAULT_SCRAPE_POLICY["blocked"],
    }
    for candidate in SCRAPE_POLICIES:
        if not candidate["match"](url):
            continue
        if backends is None and candidate.get("backends"):
            # No caller-supplied order: adopt the policy's full preferred order.
            enabled = list(candidate["backends"])
        else:
            # Caller supplied an explicit backend order (e.g. the search
            # orchestrator). Keep that order but make sure policy-mandated
            # fallbacks are still appended so URL-specific behavior is not
            # silently dropped.
            for backend in candidate.get("ensure_backends", ()):
                if backend not in enabled:
                    enabled.append(backend)
        policy["name"] = candidate["name"]
        policy["backends"] = enabled
        policy["jina"].update(candidate.get("jina", {}))
        policy["tavily"].update(candidate.get("tavily", {}))
        policy["blocked"] = candidate.get("blocked")
        break
    return policy


def _key_candidates(single_key: str = "", keys: list[str] | tuple[str, ...] | None = None) -> list[str]:
    if keys is not None:
        return [str(key) for key in keys if key]
    return [single_key] if single_key else []


def _key_candidates_from(value: Any) -> list[str]:
    """Normalize a key source to a list of credential strings."""
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if item]
    return [str(value)]


def _candidate_for(provider: str, key: str) -> KeyCandidate:
    return KeyCandidate(key=key, key_id=key_id_for(provider, key), fingerprint=key_fingerprint(key))


def keys_for_backend(provider: str, value: Any) -> list[KeyCandidate]:
    """Build unfiltered key candidates for one backend.

    Callers with a state store pass ``KeyManager.candidates(...)`` results
    instead; this helper covers stateless/test callers that just need
    ``ScrapeContext.keys_by_backend`` populated.
    """
    return [_candidate_for(provider, key) for key in _key_candidates_from(value)]


@dataclass
class ScrapeContext:
    """Carrier for everything a single scrape call needs.

    ``keys_by_backend`` maps each generic backend to its filtered key
    candidates (already passed through ``KeyManager.candidates``). Other fields
    are shared infrastructure or per-call options.
    """

    keys_by_backend: dict[str, list[KeyCandidate]] = field(default_factory=dict)
    deadline: float | None = None
    site_memory: Any = None
    key_manager: Any = None
    scrape_chars: int | None = None
    timeout: float = _DEFAULT_SCRAPE_TIMEOUT_SECONDS
    twitter_cookies: Any = ""
    # Firecrawl falls back to its anonymous channel only when no key is
    # configured; a configured-but-unusable pool must surface a real error.
    firecrawl_keys_configured: bool = False
    primary: str | None = None
    backends: tuple[str, ...] | list[str] | None = None
    # True only for caller-forced backend lists (``--backend``): configuration
    # chains skip keyless backends at runtime instead of failing eagerly.
    strict_backends: bool = False
    # Wall-clock cap for one backend call (one key, or Jina's anonymous
    # channel). Without it a single hung call could spend the whole page
    # budget and starve every fallback after it. ``None`` means no cap.
    backend_timeout: float | None = None

    def keys_for(self, backend: str) -> list[KeyCandidate]:
        """Key pool of the provider behind a channel (``jina_key`` → ``jina``)."""
        return list(self.keys_by_backend.get(backend_provider(backend)) or [])

    def remaining_timeout(self) -> float:
        if self.deadline is None:
            return float(self.timeout)
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            return 0.0
        return min(float(self.timeout), remaining)

    def attempt_timeout(self) -> float:
        """Budget for one backend call: the page budget, capped by ``backend_timeout``."""
        remaining = self.remaining_timeout()
        if self.backend_timeout is None:
            return remaining
        return min(remaining, float(self.backend_timeout))


def _is_target_failure(result: dict) -> bool:
    """True when the failure came from the target page, not the credential."""
    return result.get("origin") == "target" or result.get("error_origin") == "target"


def _attempt_error_fields(result: dict) -> dict:
    """Structured kind/origin for site memory; scrapers emit both spellings."""
    return {
        "error_type": str(result.get("kind") or result.get("error_type") or ""),
        "error_origin": str(result.get("origin") or result.get("error_origin") or ""),
    }


def _result_is_rate_limited(result: dict) -> bool:
    return bool(result.get("rate_limited")) or result.get("kind") == _ERROR_KIND_RATE_LIMIT


_LOCAL_SKIP_KEY = "_local_skip"


def _local_skip_result(target: str, error: str, **extra: Any) -> dict:
    """Error diagnostic for a backend skipped locally before any network request."""
    return {"url": target, "error": error, _LOCAL_SKIP_KEY: True, **extra}


def _is_local_skip(result: Any) -> bool:
    return isinstance(result, dict) and bool(result.get(_LOCAL_SKIP_KEY))


def _without_local_skip(result: dict) -> dict:
    return {key: value for key, value in result.items() if key != _LOCAL_SKIP_KEY}


def _record_key_result(
    provider: str, candidate: KeyCandidate, result: dict, key_manager,
    *, started_at: datetime | None = None,
) -> None:
    # A target-page failure is neutral to credential health, including any
    # auth failure another in-flight request may already have recorded.
    if key_manager is None or _is_target_failure(result):
        return
    outcome = key_manager.classify_result(provider, result)
    try:
        key_manager.record_result(provider, candidate, outcome, started_at=started_at)
    except TypeError:
        # Managers that predate causal gating keep the plain signature.
        key_manager.record_result(provider, candidate, outcome)


def _scrape_with_key_candidates(
    provider: str,
    candidates: list[KeyCandidate],
    call: Callable[[str], dict],
    *,
    deadline: float | None = None,
    key_manager=None,
) -> dict | None:
    """Run ``call`` against each candidate; return the first non-error row or the
    last error row. Iteration stops when the failure is not key-retryable.

    State-aware managers reserve the least-recently-used eligible key under a
    write lock, so concurrent scrapes spread across the pool instead of all
    retrying the head of one snapshot.
    """
    last: dict | None = None
    issued = False
    remaining = list(candidates)
    while remaining:
        if deadline is not None and time.monotonic() >= deadline:
            break
        if callable(getattr(key_manager, "reserve", None)) and all(
            isinstance(candidate, KeyCandidate) for candidate in remaining
        ):
            candidate = key_manager.reserve(provider, remaining)
            if candidate is None:
                break
            remaining.remove(candidate)
        else:
            candidate = remaining.pop(0)
            if key_manager is not None:
                key_manager.record_use(provider, candidate)
        attempt_started = time.monotonic()
        # Generation marker for causal gating: a failure recorded after this
        # call started is newer evidence than a success returned by it.
        started_at = _now()
        result = call(candidate.key)
        if not isinstance(result, dict):
            return result
        if _is_local_skip(result):
            return _without_local_skip(result) if issued else result
        issued = True
        debug_log.event(
            "scrape_key_attempt", backend=provider, key_id=candidate.key_id,
            elapsed_ms=debug_log.elapsed_ms(attempt_started),
            error=result.get("error"), url=result.get("url"),
        )
        _record_key_result(provider, candidate, result, key_manager, started_at=started_at)
        last = result
        if "error" not in result:
            return result
        if not is_key_retryable_error(result):
            return result
    return last


def _validate_delegated_url(url: str, *, deadline: float | None = None) -> str:
    """Validate a URL handed to a third-party fetch service and rebuild it.

    The provider resolves the URL on its own network, so a local DNS check adds
    no SSRF protection and wrongly rejects fake-IP/TUN routing (a local proxy
    answering 198.18.0.0/15). Everything decidable without DNS is still
    enforced: http(s) only, a host, no embedded credentials, no localhost, and
    no literal non-public IP destination.

    The provider parses the URL with its own (WHATWG) parser, which may read a
    different host than ``urllib.parse`` from the same string (a backslash
    ends the authority there). So the raw string is only input: the returned
    URL is rebuilt from the validated components, and that is what the backend
    receives.
    """
    candidate = str(url or "").strip()
    label = "scrape URL"
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in candidate):
        # urllib silently drops tab/CR/LF; never let two parsers disagree.
        raise UrlSecurityError(f"unsafe {label}: URL contains control characters")
    match = re.match(r"([A-Za-z][A-Za-z0-9+.-]*):", candidate)
    scheme = match.group(1).lower() if match else ""
    if scheme not in {"http", "https"}:
        raise UrlSecurityError(
            f"{label} uses unsupported URL scheme: {match.group(1) if match else '<missing>'}"
        )
    rest = candidate[match.end():]
    if not rest.startswith("//"):
        raise UrlSecurityError(f"{label} is missing host")
    # The authority as urllib sees it. WHATWG also stops at a backslash, so any
    # backslash here means the provider would fetch a different host.
    authority = re.split(r"[/?#]", rest[2:], maxsplit=1)[0]
    if "@" in authority:
        raise UrlSecurityError(f"{label} must not include credentials")
    if "\\" in authority:
        raise UrlSecurityError(f"unsafe {label}: host is not a valid hostname")
    try:
        parts = urllib.parse.urlsplit(candidate)
        hostname = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise UrlSecurityError(f"{label} is not a valid URL: {exc}") from exc
    if not hostname:
        raise UrlSecurityError(f"{label} is missing host")
    if parts.username is not None or parts.password is not None:
        raise UrlSecurityError(f"{label} must not include credentials")
    if deadline is not None and deadline - time.monotonic() <= 0:
        raise UrlSecurityError(f"{label} deadline exceeded")
    host, literal = validate_http_host(hostname, label=label)
    if literal is not None:
        # Forward the address exactly as validated, never its alternate spelling.
        host = f"[{literal.compressed}]" if literal.version == 6 else str(literal)
    netloc = host if port is None else f"{host}:{port}"
    try:
        path = urllib.parse.quote(parts.path, safe=_URL_PATH_SAFE)
        query = urllib.parse.quote(parts.query, safe=_URL_QUERY_SAFE)
        fragment = urllib.parse.quote(parts.fragment, safe=_URL_QUERY_SAFE)
    except UnicodeError as exc:
        raise UrlSecurityError(f"{label} is not a valid URL: {exc}") from exc
    return urllib.parse.urlunsplit((scheme, netloc, path, query, fragment))


# Characters kept verbatim when re-encoding a rebuilt URL. Existing ``%XX``
# escapes survive; a backslash, space or ``<>^|`` in the path becomes ``%5C``
# etc., so no parser can treat it as an authority or path separator.
_URL_PATH_SAFE = "/%!$&'()*+,;=:@-._~"
_URL_QUERY_SAFE = _URL_PATH_SAFE + "?"


def uses_delegated_backends(url: str, backends, *, scraper=None) -> bool:
    """Whether the known dispatcher can only delegate this acquisition.

    A custom fetch callback is an unknown/local trust boundary regardless of
    backend names. Platform dispatch also wins over any generic backend list.
    Unknown or mixed chains use the local format-only URL preflight.
    """
    if scraper is not None and scraper is not scrape_url_smart:
        return False
    if platform_scraper_for(url) is not None:
        return False
    return bool(backends) and all(name in DELEGATED_BACKENDS for name in backends)


def validate_delegated_url(url: str, *, deadline: float | None = None) -> str:
    """Public entry for the delegated-backend URL policy (no DNS, fail-closed)."""
    return _validate_delegated_url(url, deadline=deadline)


# ---------------------------------------------------------------------------
# Per-backend dispatchers. Each takes ``(target, ctx, policy)`` and returns the
# backend's dict row, or None when the backend is not currently invocable
# (e.g. cooldown without any usable key).
# ---------------------------------------------------------------------------


def _scrape_jina_anon(target: str, ctx: ScrapeContext, policy: dict) -> dict | None:
    call_timeout = ctx.attempt_timeout()
    if call_timeout <= 0:
        return _local_skip_result(target, "scrape deadline exceeded")
    if _jina_anonymous_cooling_down():
        return _local_skip_result(
            target,
            "Jina: anonymous rate limit cooldown active",
            rate_limited=True,
            kind=_ERROR_KIND_RATE_LIMIT,
            origin="provider",
        )
    # scrape_url_jina records an anonymous rate limit itself; record it in
    # exactly one place so a cooldown is never applied twice.
    attempt_started = time.monotonic()
    result = scrape_url_jina(target, "", timeout=call_timeout, **policy["jina"])
    debug_log.event(
        "scrape_key_attempt", backend="jina_anon", key_id="anonymous", url=target,
        elapsed_ms=debug_log.elapsed_ms(attempt_started),
        error=result.get("error") if isinstance(result, dict) else None,
    )
    return result


def _scrape_jina_key(target: str, ctx: ScrapeContext, policy: dict) -> dict | None:
    def _call_one(key: str) -> dict:
        call_timeout = ctx.attempt_timeout()
        if call_timeout <= 0:
            return _local_skip_result(target, "scrape deadline exceeded")
        return scrape_url_jina(
            target, key, timeout=call_timeout, skip_anonymous=True, **policy["jina"],
        )

    return _scrape_with_key_candidates(
        "jina", ctx.keys_for("jina_key"), _call_one,
        deadline=ctx.deadline, key_manager=ctx.key_manager,
    )


def _scrape_tavily(target: str, ctx: ScrapeContext, policy: dict) -> dict | None:
    candidates = ctx.keys_for("tavily")

    def _call_one(key: str) -> dict:
        call_timeout = ctx.attempt_timeout()
        if call_timeout <= 0:
            return _local_skip_result(target, "scrape deadline exceeded")
        options = policy["tavily"]
        # Tavily may retry inside one call; the cap covers the whole attempt.
        attempt_deadline = time.monotonic() + call_timeout
        if options:
            return scrape_url_tavily(
                target, key, timeout=call_timeout, deadline=attempt_deadline, **options,
            )
        return scrape_url_tavily(target, key, timeout=call_timeout, deadline=attempt_deadline)

    return _scrape_with_key_candidates(
        "tavily", candidates, _call_one,
        deadline=ctx.deadline, key_manager=ctx.key_manager,
    )


def _scrape_exa(target: str, ctx: ScrapeContext, policy: dict) -> dict | None:
    candidates = ctx.keys_for("exa")

    def _call_one(key: str) -> dict:
        call_timeout = ctx.attempt_timeout()
        if call_timeout <= 0:
            return _local_skip_result(target, "scrape deadline exceeded")
        return scrape_url_exa(
            target, key, timeout=call_timeout, max_chars=ctx.scrape_chars,
        )

    return _scrape_with_key_candidates(
        "exa", candidates, _call_one,
        deadline=ctx.deadline, key_manager=ctx.key_manager,
    )


def _firecrawl_call(target: str, ctx: ScrapeContext) -> Callable[[str], dict]:
    def _call_one(key: str) -> dict:
        call_timeout = ctx.attempt_timeout()
        if call_timeout <= 0:
            return _local_skip_result(target, "scrape deadline exceeded")
        return scrape_url_firecrawl(target, key, timeout=call_timeout)

    return _call_one


def _scrape_firecrawl_key(target: str, ctx: ScrapeContext, policy: dict) -> dict | None:
    candidates = ctx.keys_for("firecrawl_key")
    # A configured pool whose keys are all unusable is reported as such, so
    # the chain's later anonymous channel cannot hide a quota problem.
    if not candidates:
        if ctx.firecrawl_keys_configured:
            return _local_skip_result(target, "Firecrawl: all configured keys are unavailable")
        return None
    result = _scrape_with_key_candidates(
        "firecrawl", candidates, _firecrawl_call(target, ctx),
        deadline=ctx.deadline, key_manager=ctx.key_manager,
    )
    if result is None:
        if ctx.remaining_timeout() <= 0:
            return _local_skip_result(target, "scrape deadline exceeded")
        return _local_skip_result(target, "Firecrawl: all configured keys are unavailable")
    return result


def _scrape_firecrawl_anon(target: str, ctx: ScrapeContext, policy: dict) -> dict | None:
    if ctx.deadline is not None and time.monotonic() >= ctx.deadline:
        return None
    attempt_started = time.monotonic()
    result = _firecrawl_call(target, ctx)("")
    debug_log.event(
        "scrape_key_attempt", backend="firecrawl_anon", key_id="anonymous", url=target,
        elapsed_ms=debug_log.elapsed_ms(attempt_started),
        error=result.get("error") if isinstance(result, dict) else None,
    )
    return result


# ---- historical combined backends (``jina``, ``firecrawl``) ----


def _scrape_with_optional_key_pool(
    provider: str,
    candidates: list[KeyCandidate],
    call: Callable[[str], dict],
    *,
    deadline: float | None = None,
    key_manager=None,
) -> dict | None:
    """For backends that tolerate an anonymous call when no key is configured."""
    if candidates:
        return _scrape_with_key_candidates(
            provider, candidates, call, deadline=deadline, key_manager=key_manager,
        )
    if deadline is not None and time.monotonic() >= deadline:
        return None
    return call("")


def _jina_anonymous_needs_keyed_retry(result: dict) -> bool:
    """Anonymous Jina failures that a configured key may bypass.

    The shared anonymous reader can be blocked by the target site or fail
    upstream; the paid channel is independent. Rate limiting keeps its existing
    retry path, and timed-out/5xx attempts are not credential verdicts.
    """
    if _result_is_rate_limited(result):
        return True
    if result.get("kind") in {"timeout", "network"} or result.get("error_type") in {"timeout", "network"}:
        return True
    message = str(result.get("error") or "").lower()
    if "blocked" in message or "timed out" in message or "timeout" in message:
        return True
    statuses = {int(match.group(1)) for match in _HTTP_STATUS_RE.finditer(message)}
    return 403 in statuses or any(500 <= status <= 599 for status in statuses)


def _scrape_jina(target: str, ctx: ScrapeContext, policy: dict) -> dict | None:
    candidates = ctx.keys_for("jina")

    def _scrape_anonymous() -> dict:
        call_timeout = ctx.attempt_timeout()
        if call_timeout <= 0:
            return _local_skip_result(target, "scrape deadline exceeded")
        if _jina_anonymous_cooling_down():
            return _local_skip_result(
                target,
                "Jina: anonymous rate limit cooldown active",
                rate_limited=True,
                kind=_ERROR_KIND_RATE_LIMIT,
                origin="provider",
            )
        # scrape_url_jina records an anonymous rate limit itself; record it in
        # exactly one place so a cooldown is never applied twice.
        attempt_started = time.monotonic()
        result = scrape_url_jina(
            target, "", timeout=call_timeout, **policy["jina"],
        )
        debug_log.event(
            "scrape_key_attempt", backend="jina", key_id="anonymous", url=target,
            elapsed_ms=debug_log.elapsed_ms(attempt_started),
            error=result.get("error") if isinstance(result, dict) else None,
        )
        return result

    def _scrape_keyed(key: str) -> dict:
        call_timeout = ctx.attempt_timeout()
        if call_timeout <= 0:
            return _local_skip_result(target, "scrape deadline exceeded")
        return scrape_url_jina(
            target, key, timeout=call_timeout,
            skip_anonymous=True, **policy["jina"],
        )

    keyed_pool = lambda: _scrape_with_key_candidates(  # noqa: E731
        "jina", candidates, _scrape_keyed,
        deadline=ctx.deadline, key_manager=ctx.key_manager,
    )

    # No keys configured: anonymous channel is the only option.
    if not candidates:
        return _scrape_anonymous()

    # With keys present, anonymous stays first to conserve paid quota; only a
    # block/5xx/timeout (or the existing rate limit) justifies one keyed retry.
    anon = _scrape_anonymous()
    if "error" not in anon:
        return anon
    if not _jina_anonymous_needs_keyed_retry(anon):
        return anon
    keyed = keyed_pool()
    if keyed is None:
        return anon
    if not _is_local_skip(anon) and _is_local_skip(keyed):
        return _without_local_skip(keyed)
    return keyed


def _scrape_firecrawl(target: str, ctx: ScrapeContext, policy: dict) -> dict | None:
    candidates = ctx.keys_for("firecrawl")

    def _call_one(key: str) -> dict:
        call_timeout = ctx.attempt_timeout()
        if call_timeout <= 0:
            return _local_skip_result(target, "scrape deadline exceeded")
        return scrape_url_firecrawl(target, key, timeout=call_timeout)

    # Firecrawl supports keyless scraping, but only when no key is configured.
    # A configured pool whose keys are all unusable is a real error, not a
    # reason to silently spend the anonymous channel instead.
    if not candidates and ctx.firecrawl_keys_configured:
        return _local_skip_result(target, "Firecrawl: all configured keys are unavailable")
    result = _scrape_with_optional_key_pool(
        "firecrawl", candidates, _call_one,
        deadline=ctx.deadline, key_manager=ctx.key_manager,
    )
    if result is None and ctx.firecrawl_keys_configured:
        if ctx.remaining_timeout() <= 0:
            return _local_skip_result(target, "scrape deadline exceeded")
        return _local_skip_result(target, "Firecrawl: all configured keys are unavailable")
    return result


_SCRAPE_DISPATCH: dict[str, Callable[[str, ScrapeContext, dict], dict | None]] = {
    spec.name: globals()[spec.dispatch]
    for spec in _SCRAPE_BACKENDS + _LEGACY_SPECS
}


_LEGACY_OPTION_KEYS = frozenset({
    "timeout", "primary", "backends", "deadline", "site_memory", "key_manager",
    "scrape_chars", "twitter_cookies", "firecrawl_keys_configured",
    "jina_key", "jina_keys", "exa_key", "exa_keys", "firecrawl_key",
    "firecrawl_keys", "tavily_key", "tavily_keys", "strict_backends",
    "backend_timeout",
})


def _legacy_context(options: dict) -> ScrapeContext:
    """Translate the pre-context keyword arguments into a ``ScrapeContext``."""
    unknown = set(options) - _LEGACY_OPTION_KEYS
    if unknown:
        name = sorted(unknown)[0]
        raise TypeError(f"scrape_url_smart() got an unexpected keyword argument {name!r}")
    backends = options.get("backends")

    def candidates(provider: str, single: Any, many: Any) -> list[KeyCandidate]:
        return [
            _candidate_for(provider, key)
            for key in _key_candidates(str(single or ""), many)
        ]

    return ScrapeContext(
        keys_by_backend={
            "jina": candidates("jina", options.get("jina_key"), options.get("jina_keys")),
            "exa": candidates("exa", options.get("exa_key"), options.get("exa_keys")),
            "firecrawl": candidates(
                "firecrawl", options.get("firecrawl_key"), options.get("firecrawl_keys"),
            ),
            "tavily": candidates("tavily", options.get("tavily_key"), options.get("tavily_keys")),
        },
        deadline=options.get("deadline"),
        site_memory=options.get("site_memory"),
        key_manager=options.get("key_manager"),
        scrape_chars=options.get("scrape_chars"),
        timeout=options.get("timeout", _DEFAULT_SCRAPE_TIMEOUT_SECONDS),
        twitter_cookies=options.get("twitter_cookies", ""),
        firecrawl_keys_configured=bool(options.get("firecrawl_keys_configured", False)),
        primary=options.get("primary"),
        backends=tuple(backends) if backends is not None else None,
        # A caller-forced backend list must fail eagerly on a missing key; a
        # configured fallback chain skips keyless backends at runtime instead.
        strict_backends=bool(options.get("strict_backends", backends is not None)),
        backend_timeout=options.get("backend_timeout"),
    )


def scrape_url_smart(url: str, ctx: ScrapeContext | None = None, **options) -> dict:
    """Dispatch platform URLs to their scrapers; use generic backends otherwise.

    ``ctx`` carries keys, deadline, site memory and per-call options;
    omitted means the historical keyword arguments are used to build one.
    """
    if ctx is None:
        ctx = _legacy_context(options)
    elif options:
        name = sorted(options)[0]
        raise TypeError(f"scrape_url_smart() got an unexpected keyword argument {name!r}")
    return _scrape_with_context(url, ctx)


def _scrape_with_context(url: str, ctx: ScrapeContext) -> dict:
    backends = list(ctx.backends) if ctx.backends is not None else None
    if backends is not None:
        for backend in backends:
            if backend not in _BACKEND_BY_NAME:
                return normalize_scrape_result({"error": f"unknown scrape backend: {backend}"}, url=url)

    # Domain dispatch precedes generic key/backend selection, including when
    # callers pass a generic backend list for platform URLs.
    platform_spec = platform_scraper_for(url)
    if platform_spec is not None:
        backend = platform_spec.name
        try:
            safe_url = platform_spec.validate(url)
        except ValueError as exc:
            return normalize_scrape_result({"error": str(exc)}, url=url, via=backend)
        started = time.monotonic()
        result = platform_spec.scrape(
            safe_url, ctx.twitter_cookies, timeout=ctx.timeout,
            deadline=ctx.deadline,
        )
        result = normalize_scrape_result(result, url=safe_url, via=backend)
        _log_attempt(safe_url, backend, started, result, key_manager=ctx.key_manager)
        if ctx.site_memory is not None:
            ctx.site_memory.record_attempt(ScrapeAttempt(
                url=safe_url, scraper=backend, success="error" not in result,
                content_length=len(result.get("markdown") or ""),
                error_message=result.get("error"),
                elapsed_ms=int((time.monotonic() - started) * 1000),
                **_attempt_error_fields(result),
            ))
        return result

    # When a caller forces an explicit backend list, surface configuration
    # mistakes eagerly instead of letting them collapse into the generic
    # "no scrape backend available" at the end.
    if backends is not None and ctx.strict_backends:
        for backend in backends:
            spec = _BACKEND_BY_NAME[backend]
            if spec.key_required and not ctx.keys_for(backend):
                return normalize_scrape_result(
                    {"error": f"missing key for backend: {backend}"}, url=url,
                    via=backend_provider(backend),
                )

    try:
        # Generic backends delegate the fetch to a third-party service, which
        # resolves the URL from its own network. Only literal local
        # destinations are meaningful here; see _validate_delegated_url.
        safe_url = _validate_delegated_url(url, deadline=ctx.deadline)
    except UrlSecurityError as exc:
        return normalize_scrape_result({"error": str(exc)}, url=url)

    policy = _resolve_scrape_policy(safe_url, backends)

    enabled = list(policy["backends"])
    # Honor an explicit per-URL ``primary`` for load spreading: lift it to the
    # front before site memory reorders. When omitted, a caller-supplied backend
    # order remains authoritative.
    if ctx.primary in enabled:
        enabled = [ctx.primary] + [backend for backend in enabled if backend != ctx.primary]
    before_memory = list(enabled)
    if ctx.site_memory is not None:
        enabled = ctx.site_memory.reorder_backends(url, enabled)
    order = list(enabled)
    debug_log.event(
        "scrape_chain", url=safe_url, policy=policy["name"],
        requested_backends=backends, strict=ctx.strict_backends, primary=ctx.primary,
        order_before_site_memory=before_memory, order=order,
        site_memory=ctx.site_memory is not None,
        keyed_backends={name: len(ctx.keys_for(name)) for name in order},
        timeout_s=ctx.remaining_timeout(),
        backend_timeout_s=ctx.backend_timeout,
    )
    last: dict | None = None
    for backend in order:
        if ctx.deadline is not None and time.monotonic() >= ctx.deadline:
            break
        started = time.monotonic()
        dispatch = _SCRAPE_DISPATCH.get(backend)
        if dispatch is None:
            continue
        result = dispatch(safe_url, ctx, policy)
        if result is None:
            debug_log.event(
                "scrape_attempt", url=safe_url, backend=backend, status="skipped",
                reason="no usable key or deadline reached",
                elapsed_ms=debug_log.elapsed_ms(started),
            )
            continue
        local_skip = _is_local_skip(result)
        result = normalize_scrape_result(result, url=safe_url, via=backend_provider(backend))
        elapsed_ms = int((time.monotonic() - started) * 1000)
        last = result
        blocked = policy["blocked"]
        if not local_skip and blocked and blocked(result.get("markdown") or ""):
            last = normalize_scrape_result({
                "error": f"{backend}: {policy['name'].title()} blocked content fetch",
            }, url=safe_url, via=backend_provider(backend))
            _log_attempt(safe_url, backend, started, last, status="blocked", key_manager=ctx.key_manager)
            if ctx.site_memory is not None:
                ctx.site_memory.record_attempt(ScrapeAttempt(
                    url=safe_url,
                    scraper=backend,
                    success=False,
                    content_length=0,
                    error_type="blocked",
                    error_origin="target",
                    error_message=last["error"],
                    elapsed_ms=elapsed_ms,
                ))
            continue
        _log_attempt(
            safe_url, backend, started, result,
            status="skipped" if local_skip else None,
            key_manager=ctx.key_manager,
            record_usage=not local_skip,
        )
        if "error" not in result:
            result["url"] = safe_url
            if ctx.site_memory is not None:
                ctx.site_memory.record_attempt(ScrapeAttempt(
                    url=safe_url,
                    scraper=backend,
                    success=True,
                    content_length=len(result.get("markdown") or ""),
                    elapsed_ms=elapsed_ms,
                ))
            return result
        if ctx.site_memory is not None:
            ctx.site_memory.record_attempt(ScrapeAttempt(
                url=safe_url,
                scraper=backend,
                success=False,
                content_length=len(result.get("markdown") or ""),
                error_message=str(result.get("error") or ""),
                elapsed_ms=elapsed_ms,
                **_attempt_error_fields(result),
            ))
    return last or normalize_scrape_result({"error": "no scrape backend available"}, url=safe_url)


def _log_attempt(
    url: str, backend: str, started: float, result: dict, status: str | None = None,
    *, key_manager=None, record_usage: bool = True,
) -> None:
    body = result.get("markdown") or ""
    debug_log.event(
        "scrape_attempt", url=url, backend=backend,
        status=status or ("error" if result.get("error") else "ok"),
        elapsed_ms=debug_log.elapsed_ms(started),
        error=result.get("error"),
        content_length=len(body),
        truncated=result.get("truncated"),
        body_preview=debug_log.clip(body, 300) if body else None,
    )
    if record_usage and getattr(key_manager, "store", None) is not None:
        record_call(get_plugin(backend_provider(backend)).id, "scrape", failed=bool(result.get("error")))
