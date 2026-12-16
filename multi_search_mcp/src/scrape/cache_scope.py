"""Authorization boundary for automatic URL body reuse (not source-ID reads)."""
from __future__ import annotations

import hashlib
import json

from ..plugins.base import PlatformScraperSpec
from ..plugins.registry import get_plugin
from ..state.keys import jina_config_keys
from ..support.backends import KEYED_BACKENDS, LEGACY_BACKENDS, backend_provider


def _scope_keys(keys: dict, platforms: list, backends) -> dict:
    """Scope only the selected generic channels and matched platform plugins."""
    wanted = {
        backend_provider(name) for name in backends
        if name in KEYED_BACKENDS or name in LEGACY_BACKENDS
    }
    for name in platforms:
        try:
            spec = name if isinstance(name, PlatformScraperSpec) else get_plugin(name).platform_scraper
        except KeyError:
            continue
        if spec is not None:
            wanted.update(spec.credential_entries)
    return {name: value for name, value in keys.items() if name in wanted}


def url_cache_scope(
    keys: dict, providers, backends, platform_spec: PlatformScraperSpec | None, *, explicit: bool,
) -> str | None:
    """Return a versioned, opaque acquisition identity, or refuse cross-ID reuse."""
    prefix = ""
    if platform_spec is not None:
        prefix = platform_spec.cache_scope_prefix
        # Match service.run_scrape_raw: URL dispatch wins over the generic
        # chain even for direct fetches or hits from an unrelated provider.
        entries = _scope_keys(keys, [platform_spec], ())
        credential = next(
            (entries[name] for name in platform_spec.credential_entries if entries.get(name)), None,
        )
        # The platform loader may dereference a file (including an implicit
        # default). A path or mtime cannot identify the session it will read.
        if not isinstance(credential, (dict, list)):
            return None
        scoped = {platform_spec.name: credential}
    else:
        scoped = _scope_keys(keys, [], backends)
        # Reservation, health and retries can select a different account from
        # an unchanged pool. Do not treat the entire pool as one identity.
        for provider, value in scoped.items():
            pool = jina_config_keys(value) if provider == "jina" else value
            if isinstance(pool, list) and len(pool) > 1:
                return None
    identity = {
        "providers": sorted(providers), "backends": list(backends),
        "explicit": explicit, "keys": scoped,
    }
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode("utf-8")).hexdigest()
    return prefix + "url-v2:" + digest
