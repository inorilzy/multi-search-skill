"""Fetch one source or URL body, reusing the shared cache and scraper chain."""
from __future__ import annotations

import hashlib
import json
import time
import uuid

from ..plugins.registry import get_plugin, platform_scraper_for
from ..search.candidate import canonicalize_url, make_source_id
from ..search.capabilities import PROVIDER_CAPABILITIES, retention_policy_for_sources
from ..state import runtime
from ..state.content_store import ContentStore, ContentTooLargeError, DEFAULT_MAX_OBJECT_BYTES, max_acquisition_chars
from ..state.keys import credential_entries
from ..state.source_registry import SourceRegistry
from ..state.state_store import StateStore
from ..support import debug_log
from ..support.backends import KEYED_BACKENDS, backend_provider
from ..support.config import resolve_nonnegative
from ..support.requests import FetchSourceRequest, ScrapeRequest
from ..support.url_security import validate_public_http_url
from ..support.validation import request_int
from .scrape import scrape_url_smart, uses_delegated_backends, validate_delegated_url
from .service import configured_scrape_backends, run_scrape_raw


def run_fetch_source(
    request: FetchSourceRequest | dict,
    *,
    state_store: StateStore | None = None,
    scraper=None,
    keys: dict | None = None,
    config: dict | None = None,
    source_record: dict | None = None,
    prefetched_body: str | None = None,
    deadline: float | None = None,
    runtime_timeout: float | None = None,
) -> dict:
    """Fetch one registered source and persist its untrusted body briefly."""
    if isinstance(request, dict):
        request = FetchSourceRequest(**request)
    fetch_started = time.monotonic()
    if bool(request.source_id) == bool(request.url):
        raise ValueError("provide exactly one of source_id or url")
    # Validate before any network or state access, so bad input is reported as such.
    requested_max_chars = request_int(request.max_chars, "max_chars")
    if not request.use_state and request.source_id and source_record is None:
        raise ValueError("source_id fetch requires state; provide an explicit URL")

    store = (state_store or StateStore()) if request.use_state else None
    if source_record is not None and source_record.get("source_id") != request.source_id:
        raise ValueError("source record does not match source_id")
    source = source_record
    if source is None and store and request.source_id:
        source = SourceRegistry(store).get(request.source_id)
    if request.source_id and source is None:
        raise ValueError(
            "source_id is unknown or expired; call search_web again before fetch_source"
        )
    url = str(request.url or source["url"])
    resolved_config = dict(config) if config is not None else None
    if deadline is None:
        budget_started = time.monotonic()
        if resolved_config is None and request.timeout is None:
            resolved_config = runtime.load_config_safe(request.config_path)
        timeout = resolve_nonnegative(
            request.timeout, resolved_config or {}, "scrape_timeout", 60,
        )
        deadline = budget_started + timeout
    platform_spec = platform_scraper_for(url)
    if platform_spec is not None:
        platform_spec.validate(url)
    else:
        chain = ()
        if (scraper is None or scraper is scrape_url_smart) and not prefetched_body:
            if resolved_config is None and not request.backends:
                resolved_config = runtime.load_config_safe(request.config_path)
            chain = request.backends or configured_scrape_backends(resolved_config)
        if uses_delegated_backends(url, chain, scraper=scraper):
            # The provider resolves its target on its own network.
            url = validate_delegated_url(url, deadline=deadline)
        else:
            # Custom callbacks, local platforms and unknown chains: format checks only.
            validate_public_http_url(url, deadline=deadline)
    source_providers = list((source or {}).get("providers") or ["direct"])
    retention = retention_policy_for_sources(source_providers)
    source_id = str(request.source_id or "")
    if not source_id:
        response_id = f"resp_{uuid.uuid4().hex}"
        canonical_url = canonicalize_url(url)
        source_id = make_source_id(response_id, canonical_url)
        if store is not None:
            SourceRegistry(
                store, ttl_seconds=retention.max_ttl_seconds
            ).register(response_id, [{
                "source_id": source_id,
                "title": url,
                "url": url,
                "canonical_url": canonical_url,
                "content": "",
                "content_kind": "metadata",
                "providers": ["direct"],
                "body_available": False,
            }])
        source = {"providers": ["direct"]}
    max_chars = None if request.full_content else max(1, min(requested_max_chars, 20_000))

    content_store = ContentStore(store, ttl_seconds=retention.max_ttl_seconds) if store is not None else None
    cached = content_store.get(source_id) if content_store and source_id else None
    # Previous search prefetches (and generic scrapes) did not acquire platform
    # details. Only reuse bodies produced by the dedicated platform scraper.
    if cached is not None and platform_spec is not None and not str(cached.get("cache_scope") or "").startswith(platform_spec.cache_scope_prefix):
        content_store.delete_source(source_id)
        cached = None
    if cached is not None and not retention.persist_body:
        content_store.delete_source(source_id)
        cached = None
    cache_scope, platform_credential = "", None
    runtime_keys = keys
    if cached is None:
        if resolved_config is None:
            resolved_config = runtime.load_config_safe(request.config_path)
        if not prefetched_body:
            runtime_keys = runtime.load_runtime_keys(resolved_config) if keys is None else dict(keys)
            if content_store and retention.persist_body:
                # Hash only body-affecting credentials, not unrelated search keys.
                scope_backends = list(request.backends or configured_scrape_backends(resolved_config))
                scoped_keys = _scope_keys(runtime_keys, source_providers, scope_backends, platform_spec)
                cache_scope, platform_credential = (
                    platform_spec.resolve_cache_context(runtime_keys, source_providers, scope_backends, scoped_keys)
                    if platform_spec is not None else (hashlib.sha256(json.dumps({
                        "providers": sorted(source_providers), "backends": scope_backends, "keys": scoped_keys,
                    }, sort_keys=True).encode("utf-8")).hexdigest(), None)
                )
                if cache_scope:
                    cached = content_store.reuse_for_url(source_id, canonical_url=canonicalize_url(url), cache_scope=cache_scope)
    if cached is not None:
        debug_log.log_fetch(
            source_id, url, fetch_started, how="cache_hit", backend="content-store",
            body=str(cached["content"]),
        )
        return {
            "source_id": source_id,
            "url": url,
            "body": str(cached["content"])[:max_chars],
            "content_hash": cached["content_hash"],
            "content_length": len(str(cached["content"])),
            "expires_at": cached["expires_at"],
            "backend": "content-store",
            "cache_hit": True,
            "persisted": True,
            "truncated": bool(cached.get("truncated")) or (
                max_chars is not None and len(str(cached["content"])) > max_chars
            ),
            "untrusted_content": True,
        }

    updates = []
    if prefetched_body:
        result = {"markdown": prefetched_body, "via": "provider:prefetch"}
    else:
        if runtime_keys or platform_credential:
            debug_log.add_secrets((credential_entries(runtime_keys or {}), platform_credential))
        result, updates, _scrape_chars = run_scrape_raw(
            ScrapeRequest(
                url=url,
                backends=request.backends,
                # Acquire independently of preview size. Byte limits are checked
                # only when persisting, never by cropping a body to fit the cache.
                scrape_chars=max_acquisition_chars(DEFAULT_MAX_OBJECT_BYTES),
                timeout=request.timeout,
                output="json",
                use_state=request.use_state,
            ),
            state_store=store,
            scraper=scraper,
            keys=runtime_keys,
            config=resolved_config,
            deadline=deadline, runtime_timeout=runtime_timeout,
            platform_credential=platform_credential,
        )
    if result.get("error"):
        debug_log.log_fetch(source_id, url, fetch_started, how="scrape", backend=result.get("via"),
                              error=str(result["error"]))
        raise ValueError(str(result["error"]))
    body = str(result.get("markdown") or "")
    if not body:
        debug_log.log_fetch(source_id, url, fetch_started, how="scrape", backend=result.get("via"),
                              error="fetch_source returned empty body")
        raise ValueError("fetch_source returned empty body")
    acquisition_truncated = bool(result.get("truncated"))  # Before max_chars preview.
    stored = None
    persist_error = None
    if content_store and source_id and retention.persist_body:
        try:
            stored = content_store.put(
                source_id, body,
                canonical_url=canonicalize_url(url) if cache_scope else "",
                cache_scope=cache_scope,
                truncated=acquisition_truncated,
            )
        except ContentTooLargeError as exc:
            # The cache limit is UTF-8 bytes, so a large CJK page can exceed it
            # well below the character acquisition limit. The body is already
            # acquired: return it unpersisted (nothing was written) instead of
            # failing the whole fetch and discarding it.
            persist_error = {
                "reason": "content_too_large",
                "content_bytes": exc.content_bytes,
                "limit_bytes": exc.limit_bytes,
                "message": (
                    f"{exc}; body returned but not cached, so read_source and "
                    "later fetches of this source_id cannot reuse it"
                ),
            }
    response = {
        "source_id": source_id or None,
        "url": url,
        "body": body[:max_chars],
        "content_length": len(body),
        "content_hash": stored.get("content_hash") if stored else None,
        "expires_at": stored.get("expires_at") if stored else None,
        "backend": str(result.get("via") or "unknown"),
        "cache_hit": False,
        "persisted": stored is not None,
        "truncated": acquisition_truncated or (max_chars is not None and len(body) > max_chars),
        "untrusted_content": True,
        "site_scraper_updates": updates,
    }
    if persist_error is not None:
        response["persist_error"] = persist_error
    debug_log.log_fetch(
        source_id, url, fetch_started,
        # The provider already returned this body inline with its search result.
        how="search_provider_body" if prefetched_body else "scrape",
        backend=response["backend"], body=body,
        truncated=response["truncated"], persisted=response["persisted"],
    )
    return response


def _scope_keys(keys: dict, source_providers: list, backends, platform_spec=None) -> dict:
    """Body-affecting credentials: scrape backends and platform scraper keys, not search keys."""
    wanted = {str(name) for name in (backends or [])}
    scoped = {}
    for channel in wanted.intersection(KEYED_BACKENDS):
        provider = backend_provider(channel)
        if provider != channel and platform_spec is None:
            wanted.remove(channel)
            # Include an absent pool explicitly: old split-channel scopes omitted
            # the provider even when the body was fetched with a key.
            scoped[provider] = keys.get(provider)
    for provider in source_providers:
        try:
            plugin = get_plugin(str(provider))
        except KeyError:
            continue
        if plugin.platform_scraper is not None:
            wanted.update(plugin.platform_scraper.credential_entries)
    if platform_spec is not None:
        wanted.update(platform_spec.credential_entries)
    for name in list(wanted):
        capability = PROVIDER_CAPABILITIES.get(name)
        key_name = getattr(getattr(capability, "operation", None), "key_name", None)
        if key_name:
            wanted.add(key_name)
    scoped.update((name, value) for name, value in keys.items() if name in wanted)
    return scoped
