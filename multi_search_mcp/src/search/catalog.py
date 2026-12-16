"""Machine-readable source, plugin, route, alias, and environment catalog.

This module is the single source of truth for the names the Python core, the
CLI, and the desktop share. ``multi-search sources --format json`` exposes it,
and ``scripts/export_source_catalog.py`` renders the checked-in desktop
artifacts from it. Desktop code must not hand-copy these lists again.

Plugin entries add each vendor's login methods and balance capability on top of
the per-source metadata; the source entries name their owning plugin id.

Source labels, descriptions, and display marks live here too because the
desktop renders them next to the same names; keeping one catalog prevents a
renamed source from leaving a stale label behind.
"""
from __future__ import annotations

from typing import Any

from ..plugins import ProviderPlugin, builtin_plugins
from ..state.keys import CREDENTIAL_STORE_PROVIDERS, KEY_ENV_PAIRS
from .capabilities import PROVIDER_CAPABILITIES
from .search_runner import (
    ALL_SOURCE_NAMES,
    BUILTIN_ROUTE_DESCRIPTIONS,
    ROUTE_ALIASES,
    ROUTE_PROFILES,
    ROUTE_SOURCE_ORDER,
    SOURCE_ALIASES,
)

# Additive fields (such as ``plugins``) keep this version: old readers ignore
# unknown keys, and new Rust readers default missing fields to empty/None.
SCHEMA_VERSION = 1

# Credential resolution order in ``state.keys.load_keys``. Environment
# variables win over the keys file (~/.multi-search/keys.json).
KEY_RESOLUTION_ORDER = ("env", "keys_file")
# ``load_keys`` walks each provider's env aliases in declaration order and
# assigns every non-empty value, so the last non-empty alias wins.
ENV_ALIAS_PRIORITY = "last_non_empty_wins"

# Stable order for CLI/desktop display. Keyed sources first, then keyless
# search sources, then scrape-only backends. ``build_source_catalog`` fails if a
# provider is added without updating this list, so drift is loud rather than
# silent.
SOURCE_DISPLAY_ORDER = (
    "baidu",
    "brave",
    "parallel",
    "tavily",
    "exa",
    "deepseek",
    "firecrawl",
    "serpapi",
    "github_repos",
    "github_code",
    "hackernews",
    "stackoverflow",
    "sov2ex",
    "twitter",
    "jina",
)

SOURCE_LABELS = {
    "baidu": "Baidu AI 搜索",
    "brave": "Brave 搜索",
    "parallel": "Parallel",
    "tavily": "Tavily",
    "exa": "Exa",
    "deepseek": "DeepSeek",
    "firecrawl": "Firecrawl",
    "serpapi": "SerpAPI",
    "github_repos": "GitHub 仓库",
    "github_code": "GitHub 代码",
    "hackernews": "Hacker News",
    "stackoverflow": "Stack Overflow",
    "sov2ex": "V2EX",
    "twitter": "Twitter / X",
    "jina": "Jina Reader",
}

SOURCE_DESCRIPTIONS = {
    "baidu": "强大的中文搜索能力，适合中文内容检索。",
    "brave": "注重隐私的搜索引擎，提供独立索引的网络搜索结果。",
    "parallel": "AI 驱动的搜索，整合多源信息。",
    "tavily": "面向 LLM 的搜索 API，提供实时网络信息。",
    "exa": "面向开发者的搜索 API，擅长语义搜索。",
    "deepseek": "DeepSeek 网页搜索 API；只在明确选择或加入自定义分组时使用。",
    "firecrawl": "将网页转为结构化数据，适合内容抓取与分析。",
    "serpapi": "聚合多搜索引擎的 API 服务。",
    "github_repos": "搜索 GitHub 上的开源项目、代码和文档。",
    "github_code": "在 GitHub 公开仓库的文件内容中搜索代码，按仓库去重；需要 GitHub Token。",
    "hackernews": "搜索技术社区 Hacker News 的讨论。",
    "stackoverflow": "搜索 Stack Overflow 的技术问答。",
    "sov2ex": "搜索 V2EX 中文技术社区的讨论。",
    "twitter": "通过本机 Cookie 文件搜索 Twitter / X。",
    "jina": "额外网页正文抓取后端。",
}

SOURCE_MARKS = {
    "baidu": "du",
    "brave": "B",
    "parallel": "P",
    "tavily": "t",
    "exa": "X",
    "deepseek": "DS",
    "firecrawl": "f",
    "serpapi": "S",
    "github_repos": "GH",
    "github_code": "</>",
    "hackernews": "Y",
    "stackoverflow": "≋",
    "sov2ex": "V₂",
    "twitter": "𝕏",
    "jina": "J",
}

ROUTE_LABELS = {
    "default": "默认（网页综合）",
    "fast": "快速",
    "all": "全部",
    "social": "社交（Twitter）",
    "dev": "开发者（Stack Overflow / GitHub / Hacker News）",
}

_ENV_BY_KEY: dict[str, list[str]] = {}
for _env_name, _key_name in KEY_ENV_PAIRS:
    _ENV_BY_KEY.setdefault(_key_name, []).append(_env_name)


def _env_names(source_name: str, key_provider: str) -> list[str]:
    """Env aliases for one source, in ``KEY_ENV_PAIRS`` application order."""
    for candidate in (key_provider, source_name, f"{source_name}_cookies"):
        if candidate in _ENV_BY_KEY:
            return list(_ENV_BY_KEY[candidate])
    return []


def _aliases_for(source_name: str) -> list[str]:
    return sorted(alias for alias, target in SOURCE_ALIASES.items() if target == source_name)


def _routes_for(source_name: str) -> list[str]:
    return [route for route in ROUTE_SOURCE_ORDER if source_name in ROUTE_PROFILES[route]]


def _plugin_ids_by_source(plugins: tuple[ProviderPlugin, ...]) -> dict[str, str]:
    """Map every capability name to the id of the plugin that owns it.

    Scrape-only capability entries (Jina) are covered by their plugin's channel
    names; internal channel names such as ``jina_key`` are not catalog sources.
    """
    owners: dict[str, str] = {}
    for plugin in plugins:
        for name in plugin.search_sources:
            owners[name] = plugin.id
        for name in plugin.scrape_channels:
            if name in PROVIDER_CAPABILITIES:
                owners.setdefault(name, plugin.id)
    return owners


def _plugin_entry(plugin: ProviderPlugin) -> dict[str, Any]:
    return {
        "id": plugin.id,
        "label": plugin.label,
        "key_provider": plugin.key_provider,
        "search_sources": list(plugin.search_sources),
        "scrape_channels": list(plugin.scrape_channels),
        "auth_methods": [
            {
                "type": method.type,
                "label": method.label,
                "credential": method.credential,
                "purpose": method.purpose,
            }
            for method in plugin.auth_methods
        ],
        # The callable itself cannot cross the JSON boundary; consumers only
        # need to know whether a balance query exists for this plugin.
        "balance_supported": plugin.balance is not None,
        "balance_note": plugin.balance_note,
    }


def _source_entry(name: str, plugin_id: str) -> dict[str, Any]:
    capability = PROVIDER_CAPABILITIES[name]
    key_provider = capability.operation.key_name or name
    return {
        "name": name,
        "plugin": plugin_id,
        "public_name": capability.public_name,
        "label": SOURCE_LABELS[name],
        "description": SOURCE_DESCRIPTIONS[name],
        "mark": SOURCE_MARKS[name],
        "kind": capability.kind.value,
        "searchable": name in ALL_SOURCE_NAMES,
        "aliases": _aliases_for(name),
        "key_provider": key_provider,
        "keyed": key_provider in CREDENTIAL_STORE_PROVIDERS,
        # Works without a key; a saved key only raises quota (e.g. Stack Exchange).
        "key_optional": capability.operation.auth_mode.value in {"optional_api_key", "token_or_cli"},
        "cookie": name == "twitter",
        "env": _env_names(name, key_provider),
        "routes": _routes_for(name),
        "max_count": capability.search.max_count,
    }


def _route_aliases_for(name: str) -> list[str]:
    return sorted(alias for alias, target in ROUTE_ALIASES.items() if target == name)


def _route_entry(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "label": ROUTE_LABELS[name],
        "description": BUILTIN_ROUTE_DESCRIPTIONS[name],
        "aliases": _route_aliases_for(name),
        "sources": list(ROUTE_SOURCE_ORDER[name]),
    }


def build_configured_source_catalog(config: dict) -> dict[str, Any]:
    """Overlay configured memberships, including globally disabled sources."""
    # Snapshot exports need only built-in constants; load config parsing only
    # for the CLI overlay so export imports stay independent of the resolver.
    from .resolve import resolve_configured_routes, resolve_default_route

    routes = resolve_configured_routes(config)
    resolve_default_route(config, routes)
    catalog = build_source_catalog()
    catalog["routes"] = [
        {
            "name": route_id,
            "label": definition.label,
            "description": definition.description,
            "aliases": _route_aliases_for(route_id),
            "sources": list(definition.sources),
        }
        for route_id, definition in routes.items()
    ]
    for source in catalog["sources"]:
        source["routes"] = [
            route["name"] for route in catalog["routes"] if source["name"] in route["sources"]
        ]
    return catalog


def build_source_catalog() -> dict[str, Any]:
    """Return the shared catalog. Deterministic: safe to snapshot in artifacts."""
    expected = set(PROVIDER_CAPABILITIES)
    missing = sorted(expected - set(SOURCE_DISPLAY_ORDER))
    stale = sorted(set(SOURCE_DISPLAY_ORDER) - expected)
    if missing or stale:
        raise RuntimeError(
            "source display order is out of sync with PROVIDER_CAPABILITIES "
            f"(missing: {missing or 'none'}; stale: {stale or 'none'})"
        )

    plugins = builtin_plugins()
    plugin_ids = _plugin_ids_by_source(plugins)
    unowned = sorted(expected - set(plugin_ids))
    if unowned:
        raise RuntimeError(f"catalog sources without an owning plugin: {unowned}")

    return {
        "schema_version": SCHEMA_VERSION,
        "key_resolution": {
            "order": list(KEY_RESOLUTION_ORDER),
            "env_alias_priority": ENV_ALIAS_PRIORITY,
            "description": (
                "Environment variables override ~/.multi-search/keys.json. "
                "Within one provider the env aliases are "
                "applied in listed order and the last non-empty value wins."
            ),
        },
        "env": {
            "alias_priority": ENV_ALIAS_PRIORITY,
            "providers": {key: list(names) for key, names in _ENV_BY_KEY.items()},
        },
        "credential_store_providers": list(CREDENTIAL_STORE_PROVIDERS),
        "source_aliases": dict(sorted(SOURCE_ALIASES.items())),
        "plugins": [_plugin_entry(plugin) for plugin in plugins],
        "sources": [_source_entry(name, plugin_ids[name]) for name in SOURCE_DISPLAY_ORDER],
        "routes": [_route_entry(name) for name in ROUTE_SOURCE_ORDER],
    }
