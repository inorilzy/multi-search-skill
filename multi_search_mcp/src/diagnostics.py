"""Diagnostics: source listing, key provenance, and doctor probes."""
from __future__ import annotations

import time

from .scrape.service import configured_scrape_backends
from .search.query_plan import build_query_plan
from .search.query_policy import QueryFusionPolicy
from .search.resolve import SearchPlanRequest, resolve_search_plan
from .search.search_runner import ALL_SOURCE_NAMES, available_routes
from .search.rerank import RerankPolicy
from .state import runtime
from .state.keys import (
    DISPLAY_KEYS_FILE, KEY_ENV_NAMES, KeysError, count_jina_keys, credential_entries,
    default_keys_file, key_sources, keys_file_permission_warning,
)
from .state.operations import key_status, site_scraper_stats
from .state.state_store import StateStore
from .support import config as config_support
from .support.config import CONFIG_SCHEMA_VERSION, config_list, load_config, resolve_config_path_source
from .support.secrets import scrub_secrets


# Stable desktop handshake. Only settings live in config.sqlite; keys are in keys.json.
CONFIG_STORAGE_BACKEND = "keys-file"


def config_storage() -> dict:
    """The config storage protocol this CLI speaks. Never reads secrets."""
    return {"backend": CONFIG_STORAGE_BACKEND, "schema_version": CONFIG_SCHEMA_VERSION}


def twitter_cookie_storage(config: dict) -> dict:
    """Where X cookies come from; never reads the cookies.

    Only file mode exists. A legacy ``twitter_cookies_mode`` setting is ignored.
    """
    return {"mode": "file", "boundary": "plaintext cookie file; not encrypted by multi-search"}


def list_sources(include_key_status: bool = False, include_scraper_stats: bool = False) -> dict:
    response = {"routes": available_routes(), "sources": sorted(ALL_SOURCE_NAMES)}
    store = None
    if include_key_status or include_scraper_stats:
        store = StateStore()
    if include_key_status:
        response["key_status"] = key_status(store=store)
    if include_scraper_stats:
        response["site_scraper_stats"] = site_scraper_stats(store=store)
    return response


def keys_file_warnings() -> list[str]:
    """Advisory warnings about the plaintext keys file (POSIX permissions)."""
    try:
        warning = keys_file_permission_warning(default_keys_file())
    except (OSError, KeysError):
        return []
    return [warning] if warning else []


def doctor_data(include_keys: bool = True, include_network: bool = False) -> dict:
    keys: dict = {}
    keys_error: str | None = None
    # Same config-scoped Twitter path reference as runtime, so diagnostics agree with search.
    try:
        doctor_config = load_config()
    except (ValueError, TypeError):
        doctor_config = {}
    try:
        keys = credential_entries(runtime.load_runtime_keys(doctor_config))
    except KeysError as exc:
        # A corrupt key file should be diagnosed, not raised.
        keys_error = str(exc)
    store = StateStore()
    config_path, config_path_source = resolve_config_path_source()
    user_config = config_support.USER_CONFIG_PATH
    config_shadowed = config_path_source == "sqlite" and user_config.is_file()
    config_warnings = []
    if config_shadowed:
        config_warnings.append(
            f"用户 JSON 配置 {user_config} 与 config.sqlite 同时存在；"
            "config.sqlite 的 settings 记录优先，JSON 配置已被遮蔽且不再被读取。"
        )
    config_error = None
    route_names = available_routes()
    try:
        config = load_config()
        doctor_plan = resolve_search_plan(SearchPlanRequest(), config)
        configured_scrape_backends(config)
        # Configured routes (desktop JSON) are what a real search accepts.
        route_names = list(getattr(doctor_plan, "available_routes", route_names))
        variants = config_list(config, "expand") or config_list(config, "expand_queries")
        query_plan = build_query_plan("doctor", variants)
        QueryFusionPolicy.from_config(config).weights(query_plan.queries, query_plan.primary_query)
    except (ValueError, TypeError) as exc:
        config_error = scrub_secrets(exc, keys)
    data = {
        "server": "multi-search",
        "config_storage": config_storage(),
        "twitter_cookie_storage": twitter_cookie_storage(doctor_config),
        "state_path": str(store.path),
        "config_path": str(config_path),
        "config_path_source": config_path_source,
        "config_shadowed": config_shadowed,
        "config_warnings": config_warnings,
        "config_loaded": config_error is None and config_path.exists(),
        "config_status": "error" if config_error else "ok" if config_path.exists() else "defaults",
        "key_sources": {
            "env": KEY_ENV_NAMES,
            "file": DISPLAY_KEYS_FILE,
            "state": str(store.path),
        },
        "routes": route_names,
        "keys_file_warnings": keys_file_warnings(),
        "network_checked": False,
        "network_ok": None,
        "network_checks": [],
    }
    if config_error:
        data["config_error"] = config_error
    else:
        # Desktop passes its own --timeout for retrieval. These stages follow it serially.
        policy = RerankPolicy.from_config(config)
        data["search_stage_budgets"] = {
            "rerank_s": policy.rerank_timeout if policy.enabled and policy.model_weight else 0,
            "fetch_s": doctor_plan.scrape_timeout,
        }
    if include_network:
        from .support.http import urlopen_retry

        deadline = time.monotonic() + 5.0
        for url in (
            "https://hn.algolia.com/api/v1/search?query=python&hitsPerPage=1",
            "https://api.github.com/rate_limit",
        ):
            check = {"url": url, "status": "ok"}
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("network probe budget exhausted")
                with urlopen_retry(url, timeout=remaining) as response:
                    response.read(1)
            except Exception as exc:  # diagnostic boundary: report each failed probe
                check.update(status="error", error=scrub_secrets(exc, keys))
            data["network_checks"].append(check)
        data["network_checked"] = True
        data["network_ok"] = all(row["status"] == "ok" for row in data["network_checks"])
    if keys_error:
        data["keys_error"] = keys_error
    if include_keys:
        try:
            data["key_sources"] = key_sources()
        except Exception as exc:  # diagnostic boundary: provenance is advisory
            data["key_sources_error"] = scrub_secrets(exc, keys)
        data["configured_keys"] = {name: bool(value) for name, value in keys.items()}
        data["key_status"] = key_status(store=store)
        data["jina_keys_active_total"] = count_jina_keys(keys.get("jina"))
    return data
