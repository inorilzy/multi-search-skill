"""Twitter / X provider declaration."""
import hashlib
import json
import os

from ..base import AuthMethod, PlatformCredentialSnapshot, PlatformScraperSpec, ProviderPlugin

_TWITTER_CREDENTIAL_ENTRIES = ('twitter_cookies_path', 'twitter', 'twitter_cookies')


def _scraper():
    # Late import: tests patch these historical symbols, and this declaration
    # must not pull in the scrape package at import time.
    from ...scrape.scrapers import twitter

    return twitter


def _select_twitter_credential(keys: dict):
    """Return the first non-empty Twitter credential entry in lookup priority order."""
    source_keys = keys or {}
    for entry in _TWITTER_CREDENTIAL_ENTRIES:
        value = source_keys.get(entry)
        if isinstance(value, str):
            if value.strip():
                return value
        elif value:
            return value
    return ""


def _twitter_credential_snapshot(keys: dict) -> PlatformCredentialSnapshot | None:
    """Resolve one normalized effective X cookie snapshot and its SHA-256 fingerprint.

    Uses the same credential lookup order and cookie loader as the X scraper so
    in-place cookie file replacements, deletions, and format variations are
    reflected accurately and the request's cache scope and scrape share one
    normalized cookie snapshot without re-reading disk or mutating caller state.
    Returns ``None`` when no valid session can be resolved so callers avoid
    cross-request cache reuse.
    """
    from ...providers.xkit import load_twitter_cookies

    raw = _select_twitter_credential(keys)
    if not isinstance(raw, (str, os.PathLike, dict, list)):
        return None
    try:
        normalized = load_twitter_cookies(raw)
    except Exception:
        return None
    if not isinstance(normalized, dict):
        return None
    if not all(
        isinstance(normalized.get(name), str) and normalized[name].strip()
        for name in ("auth_token", "ct0")
    ):
        return None
    try:
        canonical = json.dumps(
            normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        )
    except (TypeError, ValueError):
        return None
    identity = hashlib.sha256(b"twitter-session-v1\0" + canonical.encode("utf-8")).hexdigest()
    return PlatformCredentialSnapshot(identity=identity, credential=json.loads(canonical))


def _twitter_cache_identity(keys: dict) -> str | None:
    """Return an opaque SHA-256 fingerprint of the effective normalized X session."""
    snapshot = _twitter_credential_snapshot(keys)
    return snapshot.identity if snapshot is not None else None


def search_specs():
    # Resolve the historical module symbols at call time for monkeypatch callers.
    from ...search import registry

    return (
        registry._provider_spec(
            "twitter",
            call=lambda q, cfg, ctx, key: registry.call_optional_timeout(
                registry.search_twitter,
                q,
                cfg.counts["twitter"],
                _select_twitter_credential(cfg.keys),
                timeout=ctx.timeout,
                deadline=ctx.deadline, publish_partial=ctx.publish_partial,
            ),
        ),
    )


PLUGIN = ProviderPlugin(
    id='twitter',
    label='Twitter / X',
    key_provider='twitter',
    search_sources=('twitter',),
    search_specs=search_specs,
    auth_methods=(
        AuthMethod("api", "Cookie 凭据", "twitter"),
        AuthMethod("web", "Chrome 登录", "twitter"),
    ),
    balance_note='Twitter / X 仅支持 Cookie 登录，搜索无余额查询接口。',
    platform_scraper=PlatformScraperSpec(
        name='twitter',
        matches=lambda url: _scraper().is_twitter_url(url),
        validate=lambda url: _scraper().validate_twitter_url(url),
        scrape=lambda url, credential, *, timeout, deadline: _scraper().scrape_url_twitter(
            url, cookies=credential, timeout=timeout, deadline=deadline,
        ),
        credential_entries=_TWITTER_CREDENTIAL_ENTRIES,
        cache_scope_prefix='twitter-detail-v1:',
        cache_identity=_twitter_cache_identity,
        credential_snapshot=_twitter_credential_snapshot,
    ),
)
