"""Twitter / X provider declaration."""
from ..base import AuthMethod, PlatformScraperSpec, ProviderPlugin


def _scraper():
    # Late import: tests patch these historical symbols, and this declaration
    # must not pull in the scrape package at import time.
    from ...scrape.scrapers import twitter

    return twitter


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
                cfg.keys.get("twitter") or cfg.keys.get("twitter_cookies", ""),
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
        credential_entries=('twitter_cookies_path', 'twitter', 'twitter_cookies'),
        cache_scope_prefix='twitter-detail-v1:',
    ),
)
