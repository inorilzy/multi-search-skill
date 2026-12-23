"""Full search-and-fetch flow: candidates first, then ranked body previews."""
from __future__ import annotations

import time
from collections.abc import Callable

from .scrape.fetch import run_fetch_source
from .scrape.stage import run_ranked_fetch_stage
from .search.candidate import SEARCH_RESULT_LIMIT
from .search.candidates import run_search_candidates, search_outcome
from .state import runtime
from .state.keys import credential_entries
from .state.state_store import StateStore
from .support import debug_log
from .support.config import resolve_int, resolve_nonnegative
from .support.format import body_preview_start
from .support.models import normalize_scrape_result
from .support.requests import FetchSourceRequest, SearchWebRequest
from .support.secrets import scrub_secrets


def _scrub_error_text(value: str, secrets) -> str:
    return scrub_secrets(value, secrets, limit=max(len(value), 2000))


def _reraise_scrubbed(exc: Exception, secrets) -> None:
    original = str(exc)
    scrubbed = _scrub_error_text(original, secrets)
    if scrubbed != original:
        try:
            raise type(exc)(scrubbed) from None
        except TypeError:
            raise RuntimeError(scrubbed) from None
    raise


def _scrub_error_rows(rows, secrets) -> None:
    for row in rows or ():
        if isinstance(row, dict) and isinstance(row.get("error"), str):
            original = row["error"]
            scrubbed = _scrub_error_text(original, secrets)
            if scrubbed != original:
                row["error"] = scrubbed


def _scrub_search_response_errors(response: dict, secrets) -> None:
    _scrub_error_rows(response.get("errors"), secrets)
    for status_row in response.get("provider_status") or ():
        if isinstance(status_row, dict):
            _scrub_error_rows(status_row.get("errors"), secrets)
    diagnostics = response.get("diagnostics")
    if isinstance(diagnostics, dict):
        if diagnostics.get("provider_failures") is not response.get("errors"):
            _scrub_error_rows(diagnostics.get("provider_failures"), secrets)
        for query_failure in diagnostics.get("query_failures") or ():
            if isinstance(query_failure, dict):
                _scrub_error_rows(query_failure.get("errors"), secrets)


def run_search_web(
    request: SearchWebRequest | dict,
    *,
    providers: dict | None = None,
    keys: dict | None = None,
    config: dict | None = None,
    state_store: StateStore | None = None,
    query_runs_observer: Callable[[list[tuple[str, list[dict]]]], None] | None = None,
    scraper=None,
    reranker=None,
    plan=None,
    scrape_chars: int | None = None,
    scrape_timeout: int | None = None,
    scrape_concurrency: int | None = None,
) -> dict:
    """Fuse all returned candidates, then fetch the final 15 in RRF order.

    With ``request.no_fetch`` the flow stops after fusion: no body fetch, no
    body-cache write, and ``diagnostics.body_fetch_mode == "candidates"``.
    ``plan`` lets a caller that already resolved the search plan reuse it
    instead of resolving the same request twice.
    """
    if isinstance(request, dict):
        request = SearchWebRequest(**request)
    flow_started = time.monotonic()
    resolved_config = runtime.load_config_safe(request.config_path) if config is None else dict(config)
    # Candidate planning also validates scrape defaults. Preserve explicit
    # overrides there, before provider calls, as well as in the fetch stage.
    resolved_config.update({
        key: value for key, value in (
            ("scrape_chars", scrape_chars), ("scrape_timeout", scrape_timeout),
            ("scrape_concurrency", scrape_concurrency),
        ) if value is not None
    })
    if keys is None:
        loaded = runtime.load_runtime_key_context(resolved_config)
        runtime_keys, runtime_key_errors = loaded.keys, loaded.errors
    else:
        runtime_keys, runtime_key_errors = dict(keys), {}
    runtime_secrets = credential_entries(runtime_keys)
    debug_log.add_secrets(runtime_secrets)
    store = (state_store or StateStore()) if request.use_state else None
    prefetched = {}
    try:
        response = run_search_candidates(
            request, providers=providers, keys=runtime_keys, key_errors=runtime_key_errors,
            config=resolved_config,
            state_store=store, query_runs_observer=query_runs_observer,
            prefetched_bodies=prefetched, persist_bodies=not request.no_fetch,
            reranker=reranker, plan=plan,
        )
    except Exception as exc:
        _reraise_scrubbed(exc, runtime_secrets)
    _scrub_search_response_errors(response, runtime_secrets)
    if request.no_fetch:
        # Candidate-only mode: the response keeps the ranked hits and provider
        # status, but no body is fetched and no body cache entry is written, so
        # only the search budget (not the scrape budget) can make it time out.
        response["scrapes"] = []
        response["site_scraper_updates"] = []
        response["diagnostics"].update(
            result_limit=SEARCH_RESULT_LIMIT,
            body_fetch_count=0,
            body_success_count=0,
            body_failures=[],
            body_fetch_mode="candidates",
        )
        debug_log.log_search_response(response, flow_started)
        return response
    max_chars = max(1, min(resolve_int(scrape_chars, resolved_config, "scrape_chars", 1200), 20_000))
    body_timeout = resolve_nonnegative(scrape_timeout, resolved_config, "scrape_timeout", 60)
    concurrency = max(1, resolve_int(scrape_concurrency, resolved_config, "scrape_concurrency", 5))
    body_deadline = time.monotonic() + body_timeout
    fetch_stage_started = time.monotonic()
    debug_log.event(
        "fetch_stage_start", hit_count=len(response["results"]),
        timeout_s=body_timeout, concurrency=concurrency, preview_chars=max_chars,
    )

    def fetch(hit, remaining):
        started = time.monotonic()
        try:
            return run_fetch_source(
                FetchSourceRequest(
                    source_id=hit["source_id"], full_content=True,
                    use_state=request.use_state,
                ),
                state_store=store, scraper=scraper, keys=runtime_keys,
                config=resolved_config, source_record=hit,
                prefetched_body=prefetched.get(hit["canonical_url"]),
                deadline=body_deadline,
                runtime_timeout=remaining,
            )
        except Exception as exc:
            error = scrub_secrets(exc, runtime_secrets)
            debug_log.event(
                "fetch_failed", source_id=hit["source_id"], url=hit["url"],
                elapsed_ms=debug_log.elapsed_ms(started), error=error,
            )
            return {"source_id": hit["source_id"], "url": hit["url"], "error": error}

    fetched = run_ranked_fetch_stage(
        response["results"], fetch=fetch, timeout=body_timeout, concurrency=concurrency,
        deadline=body_deadline,
    )
    scrapes = []
    persist_failures = []
    for hit, body_result in zip(response["results"], fetched["results"]):
        body_error = body_result.get("error")
        if isinstance(body_error, str) and body_error:
            body_error = _scrub_error_text(body_error, runtime_secrets)
        page = normalize_scrape_result({
            "title": hit["title"], "markdown": body_result.get("body"),
            "length": body_result.get("content_length"),
            "truncated": bool(body_result.get("truncated")),
            "error": body_error,
        }, url=hit["url"], via=body_result.get("backend") or "")
        page["source_id"] = hit["source_id"]
        scrapes.append(page)
        if page.get("error"):
            hit["body_error"] = page["error"]
            hit["body_available"] = False
            continue
        body = page["markdown"]
        start = body_preview_start(body, hit["title"], max_chars, hit.get("content") or "")
        end = min(len(body), start + max_chars)
        page.update(
            markdown=body[start:end], preview_start=start, preview_end=end,
            truncated=page["truncated"] or start > 0 or end < len(body),
            persisted=bool(body_result.get("persisted")),
        )
        hit.update(
            body_available=True,
            body_truncated=page["truncated"],
            body_backend=page["via"],
            body_persisted=bool(body_result.get("persisted")),
        )
        if body_result.get("persist_error"):
            # The preview is valid, but the full body was too large to cache.
            page["persisted"] = False
            page["persist_error"] = body_result["persist_error"]["message"]
            hit["body_persisted"] = False
            persist_failures.append({
                "source_id": hit["source_id"], "url": hit["url"],
                **body_result["persist_error"],
            })
    response["scrapes"] = scrapes
    debug_log.event(
        "fetch_stage_done", elapsed_ms=debug_log.elapsed_ms(fetch_stage_started),
        success_count=sum(not row.get("error") for row in scrapes),
        failures=[
            {"url": row.get("url"), "error": row.get("error")}
            for row in scrapes if row.get("error")
        ],
    )
    response["site_scraper_updates"] = [
        update for result in fetched["results"]
        for update in result.get("site_scraper_updates", [])
    ]
    body_errors = [
        {key: row[key] for key in ("source_id", "url", "error")}
        for row in scrapes if row.get("error")
    ]
    response["errors"].extend({**error, "stage": "fetch"} for error in body_errors)
    response["outcome"] = search_outcome(
        response.get("provider_status") or [], response["errors"], response["results"],
    )
    response["diagnostics"].update(
        result_limit=SEARCH_RESULT_LIMIT,
        body_fetch_count=len(response["results"]),
        body_success_count=sum(not row.get("error") for row in scrapes),
        body_failures=body_errors,
        body_persist_failures=persist_failures,
    )
    debug_log.log_search_response(response, flow_started)
    return response
