"""DeepSeek Web Search provider, available only through explicit selection."""
from ..base import AuthMethod, ProviderPlugin


def search_specs():
    from ...search import registry

    return (
        registry._provider_spec(
            "deepseek",
            missing_message="missing DEEPSEEK_API_KEY",
            call=lambda q, cfg, ctx, key: registry.call_optional_timeout(
                registry.search_deepseek, q, key, cfg.counts["deepseek"],
                timeout=ctx.timeout, deadline=ctx.deadline,
            ),
        ),
    )


PLUGIN = ProviderPlugin(
    id="deepseek",
    label="DeepSeek",
    key_provider="deepseek",
    search_sources=("deepseek",),
    search_specs=search_specs,
    auth_methods=(AuthMethod("api", "API Key", "deepseek"),),
    balance_note="不自动查询余额；可在 DeepSeek 开放平台查看。",
)
