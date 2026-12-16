# CLI-only installation and workflow

Requires Python 3.10+, Git, and [uv](https://docs.astral.sh/uv/getting-started/installation/).
The CLI runs Core directly; no MCP server or MCP client configuration is needed.

## Install

Version 0.4.3 is released. From the repository root, run:

```sh
uv tool install --force .
multi-search --help
```

To reinstall the same release use `uv tool install --force --reinstall .`.
Do not substitute guessed remote tags or URLs for the verified local artifact.
The historical distribution/module name `multi-search-mcp` / `multi_search_mcp`
is retained for compatibility; the only product command is `multi-search` and
there is no MCP entrypoint, dependency, client configuration, or persistent service.

If the command is absent from PATH, run `uv tool update-shell` and reopen the
terminal. Without uv, use a virtual environment and `python -m pip install .`
from the checkout, then `python -m multi_search_mcp.cli --help`.

Provider keys resolve once per provider: environment variables, then the
plaintext keys file `~/.multi-search/keys.json` (owner-only, mode 0600; `~` is
`USERPROFILE` on Windows and `HOME` elsewhere). The desktop app writes that same
file. When it is missing and the old `~/.search-keys.json` exists, the old file
is copied there once and is never modified; afterwards only the new file is
read. A keys file that is not valid JSON is an error. No credentials belong in
these commands. Non-secret configuration resolves from
`MULTI_SEARCH_CONFIG`, the `config.sqlite` settings record when present,
`~/.multi-search/multi-search-config.json`, then the checkout default. An
explicitly configured missing file is an error.

Twitter/X cookies resolve from `TWITTER_COOKIES_PATH`, the saved
`twitter_cookies_path`, or the `twitter` entry in `keys.json` (the desktop
import validates and writes a normalized `{name: value}` object to
`~/.multi-search/twitter-cookies.json`). Cookie files accept a `{name: value}`
JSON object, a browser-extension export list `[{name, value, domain?}]` (keeping
`x.com` / `twitter.com` entries, preferring `x.com` on duplicate names), or a
`{"cookies": ...}` wrapper when the top-level object has no `auth_token`; the
normalized map must include non-empty `auth_token` and `ct0`. A legacy
`twitter_cookies_mode` setting is ignored.

CLI installations include `xkit-py==3.0.1` from PyPI automatically via
`pyproject.toml`. In a checkout, `uv sync --locked` installs all dependencies
and removes the retired `twikit-ng` distribution. Both distributions own the
`twikit` module directory; when upgrading an existing pip environment, uninstall
`twikit-ng` before installing the project. XKit uses saved cookies and
initializes its X web session on the first request; no browser installation or
separate setup command is needed. Installation success does not verify X
connectivity or authentication.

## Shell safety for untrusted values

Queries, URLs, and page-derived keywords are untrusted data. Never paste one
into a command line unquoted or inside double quotes: a POSIX shell expands
`$(...)` and backticks in unquoted text, and PowerShell expands them in
double-quoted strings, so a URL can run a command.

- Write queries, `--expand` values, and `--keyword` in single quotes. Do not
  interpolate page text into a command; choose a short literal fragment.
- For a URL the user supplied or you observed, write the exact URL to a UTF-8
  file with your file-writing tool and pass the path:

  ```sh
  multi-search fetch --url-file /tmp/multi-search-url.txt --full-content --format json
  ```

  `--url-file -` reads the URL from stdin. Use `--url` only for plain text you
  already trust, in single quotes.
- In PowerShell, single quotes suppress expansion; if quoting is impossible, put
  the stop-parsing token `--%` before the values. Never use double quotes for
  untrusted text.
- Never use `eval`, command substitution, or hand-escaped quotes to pass page
  content. If a value contains a single quote, keep it out of the command line
  (`--url-file`) or shorten it instead of escaping by hand.

## Search, select, fetch, verify

In delegated mode, the explore subagent runs the search, fetch, and read
commands and returns the handoff from [executor.md](executor.md): candidates
plus verbatim excerpts with `start` / `end` positions. The main Agent judges
the excerpts and uses `read` with `--offset` / `--limit` to spot-check a
slice; it does not fetch full bodies itself.

## Twitter/X session management

Twitter/X supports Chrome-based session capture and status verification:

```sh
# Login using a shared session from a browser tab
multi-search login twitter --method chrome

# Check the status of the current Twitter/X session
multi-search session status twitter
# Verify the session credentials
multi-search session status twitter --verify
```

Chrome login stores the verified cookies as a `{name: value}` object directly in the
`twitter` entry of `~/.multi-search/keys.json`; no separate cookie file is written.
A `TWITTER_COOKIES_PATH` or saved `twitter_cookies_path` still takes precedence, so
clear it for the login to take effect.

The `session status` command reports the authenticated Twitter user (`@handle` and display name), the session validation status (valid/invalid/unverified), the login source (Chrome login / file import / environment variable), the fingerprint of `auth_token` and `ct0`, and the expiration time. `session status twitter --verify` triggers an active connectivity check with the XKit Twitter client.

```sh
multi-search doctor --no-keys --format human
multi-search search --source hackernews --count 3 --format json -- 'Python TaskGroup cancellation'
multi-search routes --format json
multi-search search --route '<route-id>' --expand 'TaskGroup ExceptionGroup' --expand 'TaskGroup cancellation semantics' --format json -- 'Python TaskGroup cancellation'
```

`multi-search routes --format json` lists the routes the current settings
define, with `default_route`, each route's `description`, `label`, `sources`,
and `disabled_sources`. Choose a route by its `description`, falling back to
`label` and `sources` when it has none. Omit `--route` to use `default_route`.
Run `multi-search <command> --help` for parameters and allowed values.

Put options first and the query after `--` (`multi-search search [options] -- '<query>'`).
Without `--`, a query that starts with `-` is parsed as an option and the
command fails with a usage error (exit 2) or, worse, changes the search.

`--route` takes a route id from `multi-search routes --format json`. `--source`
and `--expand` can repeat; explicit sources replace the selected route's source
list for that request, while globally disabled sources are still filtered.
Use `--source` when the user names a platform. Replace `'<route-id>'` in the
example with an id returned by route discovery.

For an explicit DeepSeek web search, use `multi-search search --source deepseek --no-fetch -- '<query>'`.
This is the billable standalone Search API, not a model tool. It needs a
`DEEPSEEK_API_KEY` or a `deepseek` entry in the keys file. No built-in route
(including `all`) adds it automatically. Extra expansions may cost extra.
Only remove `--no-fetch` if the normal body-fetch chain is wanted.

`--no-fetch` returns fused, ranked candidates only: no page bodies are fetched
and nothing is written to the body cache; every result still carries a
`source_id` for a later `fetch`. `--no-state` skips SQLite key rotation, the
content cache, and site memory for clean test or debug runs.

`--count` controls each provider's recall; Core ranks and fetches up to 15 final URLs. Keep configured timeouts unless the
user supplies a tighter budget. Inspect `results`, `scrapes` matched by
`source_id`, `provider_status`, and `errors`, then remove only clearly irrelevant
candidates. Retain all relevant or uncertain candidates without a count quota,
in original rank order, as described in [executor.md](executor.md).
Search previews can start at a matching page title or a paragraph matching the
complete search snippet to skip leading navigation. Snippet matching requires
at least 32 non-space characters and allows only whitespace differences.
Their `preview_start` / `preview_end` are zero-based character offsets in the
unchanged acquired body; the end is exclusive. `truncated` also covers an omitted
prefix. A body that fits the preview budget is returned whole.
Replace `src_...` below with an actual returned identifier:

```sh
multi-search fetch src_... --full-content --format json
multi-search read src_... --keyword 'TaskGroup' --limit 2000 --format json
multi-search fetch --url-file /tmp/multi-search-url.txt --full-content --format json
```

The last form keeps an observed or user-supplied URL out of the shell; see
[Shell safety](#shell-safety-for-untrusted-values).

`fetch --full-content` returns all acquired text, subject to acquisition and
retention limits. It does not prove the original page or discussion is complete.
`read` only reads cached passages; inspect `has_more` and `next_offset` for
paging. If content expired, fetch the source again. If the source reference
itself expired, write its previously observed URL to a file, fetch it with
`--url-file`, and use the new source ID.

The generic scrape backend chain is configured once per settings record in the
top-level `scrape_backends` array (siblings: `scrape_chars`, `scrape_timeout`).
Its order is the fallback priority: when a backend cannot fetch the page, the
next one is tried. Entries are channels: `jina_key`, `jina_anon`, `exa`,
`tavily`, `firecrawl_key`, and `firecrawl_anon` (the historical `jina` and
`firecrawl` still work with their original behaviour). Duplicates are ignored
after their first position. Omitted or `null` keeps the default order
`["jina_key", "jina_anon", "exa", "tavily", "firecrawl_key", "firecrawl_anon"]`.
An explicit empty array or an unknown name is a configuration error. Keyed
channels without a usable key are skipped at runtime; results still report
the service (`jina`, `firecrawl`, …) in `via`.
`--backend` only overrides the chain for that single `fetch` call and is not
saved to settings. URLs matched by a plugin-declared platform scraper
(currently Twitter/X) are handled by that dedicated scraper ahead of the scrape
chain. Site memory then adjusts the order per site: a pinned backend
(`site set-preference`) moves first and a cooling backend moves last; success
counts never reorder the chain.

A body larger than the cache's per-object UTF-8 byte limit is still returned in
full for that call but is not stored: the response has `persisted: false` and a
`persist_error`, so `read` and later fetches of that `source_id` cannot reuse it.

Exit codes: `0` for success (including zero matches or partial search coverage),
`1` for all search providers failing or another execution/diagnostic failure,
`2` for invalid CLI usage. JSON remains machine-readable on stdout, including
search failures and execution errors (`error` / `error_type`); human/Markdown
also show provider errors. Search JSON includes `outcome`: `success`, `empty`,
`partial`, or `failed`. These distinguish zero matches from incomplete coverage
and total provider failure without discarding per-provider errors. Failures have a
short stderr explanation. Partial failures must still be reported by the Agent.
On Windows, redirected CLI stdout/stderr use UTF-8, including non-ASCII bodies;
console streams retain their existing encoding.

`doctor --network` probes the public Hacker News and GitHub APIs under a shared
5-second budget. `network_checked` records probe execution; `network_ok` and
`network_checks` record results. This checks those endpoints' connectivity,
not every provider's credentials, quota, or search quality.

Maintenance commands share the same Core state: `multi-search keys status` /
`keys reset`, `multi-search sources --key-status --scraper-stats`, and
`multi-search site stats [site]`, `site set-preference <site> <scraper>
[--priority N] [--note TEXT]`, `site reset [site]`.
Prefer these over the legacy Python adapter module, which only forwards to Core.

## Search traces

The user's `debug_log` setting (desktop page 05, "记录搜索详情", off by default)
records each `search` / `fetch` run to `~/.multi-search/logs/runs/`: the query
and `--expand` variants as passed, the route and active sources, per-provider
timing and results, the fusion and rerank order, and every scrape backend
attempt with its timing. Traces contain queries and page text, never keys.
They record what the Agent passed to the CLI; the user's original wording
stays on the Agent's side.

Use traces when the user asks what a search did, why it was slow, or why a
page was missing:

```sh
multi-search logs list --limit 5 --format json
multi-search logs serve --open
```

`logs list` returns `run_id`, time, query, route, `outcome`, total
`elapsed_ms`, and result count per run, newest first. `logs serve` opens a
read-only page on 127.0.0.1 with the full detail; it runs until Ctrl+C, so
start it for the user rather than inside a delegated executor. An empty list
means the setting is off: tell the user where to switch it on, and leave the
setting itself to them. To trace one diagnostic run without changing the
setting, add `--debug-log <path>` to that command and read the file with
`logs list --path <path>`.

Completion: the CLI runs, the search outcome is visible, and matching links are
identified or the bodies needed for the answer were read by the executor (or
failures recorded). Each claim about page contents cites an inspected excerpt.
Use the parent Skill's delegation, evidence and stopping rules.
