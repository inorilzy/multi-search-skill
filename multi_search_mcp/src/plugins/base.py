"""Contracts shared by built-in provider plugins and their callers."""
from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal

from ..support import http as support_http

if TYPE_CHECKING:
    from ..search.search_runner import ProviderSpec


@dataclass(frozen=True)
class AuthMethod:
    type: Literal["api", "oauth", "web"]
    label: str
    credential: str
    purpose: Literal["search_key", "balance_only"] = "search_key"


@dataclass(frozen=True)
class BalanceReport:
    """Public diagnostics only: callers supply fingerprints and scrub messages."""

    provider: str
    status: Literal["ok", "unsupported", "needs_credential", "error"]
    scope: Literal["key", "team", "account"] = "key"
    unit: Literal["credits", "tokens", "searches", "usd", "requests"] = "requests"
    remaining: int | float | None = None
    limit: int | float | None = None
    used: int | float | None = None
    resets_at: str | None = None
    period: str | None = None
    key_fingerprint: str | None = None
    error_kind: str | None = None
    message: str = ""
    fetched_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class BalanceContext:
    """One request budget and an injectable ``urlopen_retry``-compatible adapter.

    ``deadline`` uses time.monotonic(), like search and scrape contexts. Use
    ``open(request)`` so both real and fake HTTP calls receive the same budget.
    The response follows urllib's context-manager/read protocol.
    """

    timeout: float = 10.0
    deadline: float | None = None
    http: Callable[..., Any] = field(default_factory=lambda: support_http.urlopen_retry)
    credentials: dict[str, Any] = field(default_factory=dict, repr=False)

    def remaining_timeout(self) -> float:
        if self.deadline is None:
            return max(0.0, float(self.timeout))
        return max(0.0, min(float(self.timeout), self.deadline - time.monotonic()))

    def open(self, request, *, retries: int = 2):
        timeout = self.remaining_timeout()
        if timeout <= 0:
            raise TimeoutError("balance request deadline exceeded")
        return self.http(request, timeout=timeout, retries=retries, deadline=self.deadline)


@dataclass(frozen=True)
class ScrapeBackendSpec:
    """Channel metadata; dispatch names resolve in the historical scrape module.

    ``order`` preserves the factory chain independently of search/plugin order.
    Nonempty ``legacy_channels`` marks a historical combined backend and records
    its expansion order for settings and desktop callers.
    """

    name: str
    key_provider: str
    key_required: bool
    supports_anonymous: bool = False
    dispatch: str = ""
    order: int = 0
    legacy_channels: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlatformCredentialSnapshot:
    """One resolved platform credential and its opaque session fingerprint."""

    identity: str
    credential: Any = field(repr=False)


@dataclass(frozen=True)
class PlatformScraperSpec:
    """A dedicated scraper that owns every URL it matches, ahead of the scrape chain.

    ``matches`` is a pure URL test (no DNS or network). ``validate`` returns the
    safe URL or raises ``UrlSecurityError``/``ValueError``. ``scrape`` is called
    as ``(url, credential, *, timeout, deadline)`` and returns a raw scrape
    result. ``credential_entries`` lists the runtime key names that affect the
    body, in lookup priority order, and scope the cache with ``cache_scope_prefix``.
    Optional ``cache_identity`` resolves an opaque session fingerprint from
    runtime keys, returning ``None`` when identity cannot be reliably determined
    so cross-request cache reuse is disabled. Optional ``credential_snapshot``
    resolves both the opaque fingerprint and the normalized credential once so
    cache scoping and scraping share the exact same effective session.
    """

    name: str
    matches: Callable[[str], bool]
    validate: Callable[[str], str]
    scrape: Callable[..., dict]
    credential_entries: tuple[str, ...]
    cache_scope_prefix: str
    excludes_prefetched_body: bool = True
    cache_identity: Callable[[dict], str | None] | None = None
    credential_snapshot: Callable[[dict], PlatformCredentialSnapshot | None] | None = None

    def resolve_credential_snapshot(self, keys: dict) -> PlatformCredentialSnapshot | None:
        """Resolve one normalized credential snapshot and opaque identity, or ``None``."""
        if self.credential_snapshot is None:
            return None
        snapshot = self.credential_snapshot(keys)
        if snapshot is None or not snapshot.identity:
            return None
        return snapshot

    def _scope_from_payload(self, payload: dict) -> str:
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
        return self.cache_scope_prefix + digest

    def resolve_cache_context(
        self,
        keys: dict,
        source_providers: list,
        backends: list,
        scoped_keys: dict,
    ) -> tuple[str, Any]:
        """Compute ``(cache_scope, credential_snapshot)`` from a single credential read."""
        if self.credential_snapshot is not None:
            snapshot = self.resolve_credential_snapshot(keys)
            if snapshot is None:
                return "", None
            return self._scope_from_payload({
                "platform": self.name,
                "providers": sorted(source_providers),
                "session": snapshot.identity,
            }), snapshot.credential
        if self.cache_identity is not None:
            identity = self.cache_identity(keys)
            if not identity:
                return "", None
            return self._scope_from_payload({
                "platform": self.name,
                "providers": sorted(source_providers),
                "session": identity,
            }), None
        return self._scope_from_payload({
            "platform": self.name,
            "providers": sorted(source_providers),
            "backends": backends,
            "keys": scoped_keys,
        }), None

    def cache_scope(
        self,
        keys: dict,
        source_providers: list,
        backends: list,
        scoped_keys: dict,
    ) -> str:
        """Compute a session-isolated cache scope, or ``""`` when identity is unreliable."""
        scope, _credential = self.resolve_cache_context(keys, source_providers, backends, scoped_keys)
        return scope


@dataclass(frozen=True)
class ProviderPlugin:
    id: str
    label: str
    key_provider: str | None
    search_sources: tuple[str, ...] = ()
    scrape_channels: tuple[str, ...] = ()
    auth_methods: tuple[AuthMethod, ...] = ()
    # Adapters may return one report or a list when the vendor exposes several
    # independent quotas (Tavily key/account, GitHub search/code_search).
    balance: Callable[[str, BalanceContext], BalanceReport | list[BalanceReport]] | None = None
    balance_note: str = ""
    balance_ttl_seconds: int = 300
    balance_credential: str | None = None
    # Prefer a dashboard login; without one, a passive search-key observation may still exist.
    balance_fallback_credential: str | None = None
    search_specs: Callable[[], tuple[ProviderSpec, ...]] | None = None
    scrape_backends: tuple[ScrapeBackendSpec, ...] = ()
    platform_scraper: PlatformScraperSpec | None = None

    def __post_init__(self) -> None:
        if self.balance_credential is None:
            object.__setattr__(self, "balance_credential", self.key_provider)
        if not self.scrape_channels:
            object.__setattr__(self, "scrape_channels", tuple(spec.name for spec in self.scrape_backends))
