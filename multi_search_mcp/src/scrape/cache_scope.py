"""Select credentials that affect URL body cache reuse."""
from __future__ import annotations

from ..plugins.registry import get_plugin
from ..search.capabilities import PROVIDER_CAPABILITIES
from ..support.backends import KEYED_BACKENDS, backend_provider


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
