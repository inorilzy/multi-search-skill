# Built-in provider plugin contract

The declarations in `builtin/<vendor>.py` own vendor membership, search calls,
channel metadata, auth methods and balance adapters. They perform no HTTP,
credential reads or discovery at import time. The registry supports built-ins
only; entry points and external plugin loading were rejected as out of scope.

- `builtin_plugins()` returns a tuple in the previous search registry order;
  GitHub contributes repos then code, and scrape-only Jina comes last.
  `get_plugin(id)` accepts exact credential-provider ids and raises `KeyError`
  for an unknown id, rather than silently accepting a misspelling. Stack
  Overflow belongs to `stackexchange`; Hacker News and SOV2EX have no key pool.
- `ProviderPlugin.search_sources` lists capability names. `search_specs()`
  returns fresh `ProviderSpec` objects, using the existing capability metadata
  helper. Vendor lambdas read `search.registry.search_*` at invocation time.
  Moving the function imports into plugins or caching specs was rejected:
  existing callers patch those historical symbols, even after registry creation.
- `scrape_backends` contains immutable `ScrapeBackendSpec` declarations. The
  public `scrape_channels` tuple is filled from them when omitted, including the
  historical `jina` and `firecrawl` names. Each channel declares its credential
  provider, required/anonymous flags, dispatcher name, and numeric `order`.
  `legacy_channels` marks a historical name and records its expansion order.
  Separate channel order was chosen because the existing scrape chain differs
  from search order. Both support constants and scrape tables consume these
  declarations; no second literal channel list is maintained.
- Dispatcher names resolve to the existing functions in `scrape.scrape`.
  Implementations remain there, including their late reads of `scrape_url_*`.
  Importing the scrape module from plugin declarations was rejected because
  support/backend imports need declarations before the dispatcher is loaded.
  The historical `scrape.scrape.ScrapeBackendSpec` import remains available.

## Platform scrapers

`ProviderPlugin.platform_scraper` is `None` or a frozen `PlatformScraperSpec`:
a dedicated scraper that owns every URL it matches, ahead of the scrape chain.
Its fields are `name` (the via/backend/site-memory scraper name), `matches(url)`
(a pure URL test with no DNS or network), `validate(url)` (returns the safe URL
or raises `UrlSecurityError`/`ValueError`), `scrape(url, credential, *, timeout,
deadline)` (returns a raw scrape result), `credential_entries` (runtime key
names that affect the body, in lookup priority order), `cache_scope_prefix`
and `excludes_prefetched_body=True` (search-provided bodies for these URLs are
never reused). Only Twitter/X declares one: `name="twitter"`, entries
`twitter_cookies_path`, `twitter`, `twitter_cookies`, and prefix
`twitter-detail-v1:`, matching the previous literal values.

`platform_scraper_for(url)` returns the first matching declaration in
`builtin_plugins()` order, or `None`. It reads the registry on every call and
keeps no cache, like the other registry helpers. Callers query it instead of
importing `scrapers.twitter` or writing Twitter constants.

The implementation stays in `scrape/scrapers/twitter.py`; the declaration's
lambdas import that module and read `is_twitter_url`, `validate_twitter_url`
and `scrape_url_twitter` at call time. The reasons match `search_specs`:
existing tests patch those historical symbols, and declarations must not import
`scrape.scrape` while support/backend modules load. Moving the functions into
the plugin, or binding them at import time, was rejected for those reasons.
A generic credential parameter replaces the `cookies=` keyword in the spec so
another platform can declare its own credential without a new field.

## Balance and auth extensions

`AuthMethod(type, label, credential, purpose="search_key")` is a frozen
dataclass. `api` means stdin credential entry, including Twitter cookies, not
an HTTP auth scheme. Twitter 的 `web` 方法用于 X，其用途也是 `search_key`。Firecrawl 也声明 OAuth 用于其 search key。Parallel
OAuth 将 `parallel_account` 用于 `balance_only`。Exa 声明了一个额外的
API 凭据 `exa_admin` 用于 `balance_only`。这些声明不会启动
登录流程。

`ProviderPlugin.balance` is either `None` or a callable with the contract
`(credential: str, ctx: BalanceContext) -> BalanceReport | list[BalanceReport]`.
Most adapters return one report; a list carries providers that expose several
independent quotas (Tavily key/account, GitHub search/code_search). All adapters
are left `None` in ticket 01. Later tickets can define the callback in their
vendor module and pass it into `PLUGIN`. The registry reads each module's current
`PLUGIN`, so replacing a frozen declaration also works without a stale registry
cache. `balance_credential` defaults to `key_provider`; an explicit empty string
means the credential is optional and the adapter falls back to an anonymous
query. Exa uses `exa_admin` and Parallel uses `parallel_account`.
`balance_ttl_seconds` defaults to 300; callers enforce caching, while adapters
only fetch/interpret their report.

`BalanceContext(timeout=10.0, deadline=None, http=...)` accepts a
`urlopen_retry`-compatible HTTP callable. `ctx.open(request, retries=2)` checks the
monotonic deadline, clamps the per-call timeout, and forwards timeout, retries
and deadline to that callable. It returns urllib's context-manager/read response
protocol. The default is the current `support.http.urlopen_retry`; tests inject
`http=fake` and never need external network. Returning a custom response wrapper
or adding a second retry implementation was rejected in favor of the existing
HTTP size, redirect and deadline protections.

`BalanceReport(provider, status, ...)` is a frozen dataclass whose `to_dict()`
includes every spec field, preserving unknown numbers as `None`. Scope defaults
to `key` and unit to `requests`; adapters set their actual scope/unit. Timestamps
are ISO8601 strings; `fetched_at` defaults to UTC now. Error kinds use the existing
`support.models.ERROR_KIND_*` strings. Adapters reuse `state.key_state.key_fingerprint`
and scrub messages before constructing reports: raw credentials and provider
response objects do not belong in this public data contract. Automatic HTTP or
secret processing in the dataclass was rejected to keep serialization pure.

## X Chrome login and session metadata

`twitter` declares `AuthMethod("web", "Chrome 登录", "twitter")` and reuses
`chrome_session.capture_session`: it opens `https://x.com/home` and reads
`Network.getCookies` for `https://x.com/`. Only host `x.com` / `.x.com` cookies
count (not `twitter.com`, not subdomains), and capture finishes only once both
`auth_token` and `ct0` are present. All existing value checks still apply. The
one exception is that, for X only, a value wrapped in one RFC 6265 DQUOTE pair is
accepted, because X sets `personalization_id` that way. Without it, every real
login would fail. The record adds `cookies` (`{name: value}`) and `expires`
(`auth_token`/`ct0` → epoch seconds, `None` for session cookies).

`chrome_login._save_twitter` verifies with xkit `client.user()` before any
write. It then stores the normalized cookie object inline in keys.json's
`twitter` entry (the shape search already accepts) and writes
`~/.multi-search/twitter-session.json`. Both use `write_keys_file_atomic`, the
existing 0600 atomic JSON writer. No separate cookie file is written: a second
copy beside keys.json was rejected by the user. Because `TWITTER_COOKIES_PATH`
and the `twitter_cookies_path` setting outrank keys.json at runtime, the
complete event carries `path_conflict: true` when either is set (or the config
cannot be read); the keys.json entry is still saved.

The metadata format belongs to `providers/xkit.py`. 08b's session status must use
`read_twitter_session` / `write_twitter_session`, not parse the file itself.
Fields (`TWITTER_SESSION_FIELDS`): `source` (`"chrome"`), `screen_name`, `user_id`
(string), `name`, `verified_at` (epoch seconds), `status` (`"valid"` at login),
`auth_token_fp` / `ct0_fp` (`key_fingerprint`, `sha256:xxxxxxxx`) and
`auth_token_expires_at` (epoch seconds or `null`). The writer drops unknown keys,
so a caller cannot persist a cookie value through it. The reader returns `None`
for a missing or malformed file rather than raising. `logout twitter` deletes the
metadata file. Storing ISO timestamps was rejected so both time fields share the
epoch-seconds unit that Chrome's cookie expiry already uses.
