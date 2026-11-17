"""Fetch X post text and replies through XKit-py using saved cookies."""
from __future__ import annotations

import asyncio
import re
import time
from urllib.parse import urlsplit

from ...support.auth import classify_error
from ...support.models import ERROR_KIND_RATE_LIMIT
from ...support.url_security import UrlSecurityError

from ...providers.xkit import load_twitter_cookies, scrub_twitter_error


REPLY_LIMIT = 20
# Seconds to wait for a next reply page once every reported reply is already loaded.
SETTLED_PAGE_WAIT = 2.0
# One reply page may take at most this long, and all reply pagination after the post body
# at most REPLY_BUDGET: a single hanging page must not hold the whole search's fetch stage.
REPLY_PAGE_WAIT = 5.0
REPLY_BUDGET = 10.0
_HOSTS = {"x.com", "www.x.com", "mobile.x.com",
          "twitter.com", "www.twitter.com", "mobile.twitter.com"}
_POST_PATH = re.compile(
    r"^/(?:[A-Za-z0-9_]{1,15}/status|i/web/status)/([0-9]+)"
    r"(?:/(?:photo|video)/[0-9]+)?/?$"
)


def is_twitter_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return (parts.scheme.lower() in {"http", "https"}
                and (parts.hostname or "").lower() in _HOSTS)
    except ValueError:
        return False


def _tweet_id(url: str) -> str:
    parts = urlsplit(url)
    if parts.username is not None or parts.password is not None:
        raise ValueError("X/Twitter post URL must not include credentials")
    if not is_twitter_url(url) or parts.port not in {None, 80, 443}:
        raise ValueError("Twitter scraper only accepts X/Twitter post URLs")
    match = _POST_PATH.fullmatch(parts.path)
    if not match:
        raise ValueError("Unsupported X/Twitter URL; use a post permalink containing /status/<id>")
    return match[1]


def validate_twitter_url(url: str) -> str:
    """Validate a post identifier URL, never an arbitrary HTTP destination.

    XKit receives only the numeric post ID and contacts its fixed X endpoints.
    No DNS lookup is needed because the supplied URL itself is never fetched.
    This check runs inside ``scrape_url_twitter`` too, so direct callers are
    covered; the dispatcher's earlier call only avoids starting the fetch.
    """
    candidate = str(url or "").strip()
    if any(ord(char) < 32 or ord(char) == 127 for char in candidate):
        raise UrlSecurityError("X/Twitter post URL must not contain control characters")
    try:
        _tweet_id(candidate)
    except ValueError as exc:
        raise UrlSecurityError(str(exc)) from None
    return candidate


def _remaining(end: float) -> float:
    remaining = end - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Twitter scrape deadline exhausted")
    return remaining


def _text(tweet) -> str:
    # XKit's text property reads legacy.full_text, which can be a long-post
    # preview. full_text also reads note_tweet_results when present.
    text = tweet.full_text
    if not isinstance(text, str) or not text.strip():
        raise ValueError("X returned an empty post/reply body")
    return text


async def _post_without_replies(client, tweet_id: str):
    """Fetch only the post via TweetResultByRestId.

    X rate-limits it separately from TweetDetail (post + replies), so the body
    is still available when the detail quota is exhausted.
    """
    from twikit.tweet import tweet_from_data

    response, _ = await client.gql.tweet_result_by_rest_id(tweet_id)
    post = tweet_from_data(client, response)
    if post is None:
        raise ValueError("X returned no post for this ID")
    return post


def _detail_failure(exc: BaseException, cookies) -> str:
    if type(exc).__name__ == "TooManyRequests" or classify_error(str(exc)) == ERROR_KIND_RATE_LIMIT:
        return "X rate limited the post-detail request (429)"
    return f"post-detail request failed: {scrub_twitter_error(exc, cookies)}"


def scrape_url_twitter(url: str, cookies: dict | str = "", timeout: float = 60, *,
                       deadline: float | None = None) -> dict:
    end = time.monotonic() + max(0.0, timeout)
    if deadline is not None:
        end = min(end, deadline)
    safe_url, cookies_dict = url, {}
    title, metadata, body, replies, incomplete = "", "", "", [], ""

    async def fetch(client, tweet_id: str) -> None:
        nonlocal title, metadata, body, incomplete
        detail_failure = ""
        try:
            full = await client.get_tweet_by_id(tweet_id)
        except (TimeoutError, asyncio.TimeoutError):
            raise
        except Exception as exc:
            try:
                full = await _post_without_replies(client, tweet_id)
            except Exception:
                raise exc from None
            detail_failure = _detail_failure(exc, cookies_dict)
        text = _text(full)
        screen = getattr(getattr(full, "user", None), "screen_name", "")
        first_line = text.split("\n", 1)[0][:120]
        title = f"@{screen}: {first_line}" if screen else first_line
        metadata = (f"[Original post]({safe_url})" + (f" · @{screen}" if screen else "")
                    + f" · ♥{getattr(full, 'favorite_count', 0)}"
                    + f" · 🔁{getattr(full, 'retweet_count', 0)}"
                    + f" · 💬{getattr(full, 'reply_count', 0)}")
        body = text
        if detail_failure:
            incomplete = f"replies not loaded: {detail_failure}"
            return
        # Optional pagination must return before the outer stage deadline so
        # session cleanup, rendering, and caching can publish the acquired body.
        # The reserve scales with the budget: a flat 0.25s was not enough on a
        # loaded Windows runner, where the outer wait_for fired right after the
        # reply cancellation and the whole fetch was reported as a timeout.
        budget = max(0.0, end - time.monotonic())
        reserve = min(1.0, max(0.25, budget * 0.15))
        reply_end = min(end - min(reserve, budget), time.monotonic() + REPLY_BUDGET)
        page = getattr(full, "replies", None)
        while page is not None:
            unread = False
            for reply in page:
                if len(replies) >= REPLY_LIMIT:
                    unread = True
                    break
                reply_text = _text(reply)
                user = getattr(getattr(reply, "user", None), "screen_name", "") or "anon"
                likes = getattr(reply, "favorite_count", 0)
                replies.append(f"  - @{user} (♥{likes}): {reply_text}")
            more = unread or bool(getattr(page, "next_cursor", None))
            if not more:
                incomplete = ""
                break
            if len(replies) >= REPLY_LIMIT:
                incomplete = f"replies limit {REPLY_LIMIT} reached; additional replies are not included"
                return
            incomplete = "more replies remain unloaded"
            reported = getattr(full, "reply_count", 0) or 0
            if reported and len(replies) >= reported:
                # X keeps a next cursor after the last reply, and that page can hang until
                # the deadline. With every reported reply loaded, give it a short wait: more
                # replies are still collected (the count can undercount), but a missing,
                # empty, slow or failing page means the thread is complete.
                wait = min(SETTLED_PAGE_WAIT, max(0.0, reply_end - time.monotonic()))
                try:
                    page = await asyncio.wait_for(page.next(), timeout=wait) if wait > 0 else None
                except Exception:
                    page = None
                if not page:
                    incomplete = ""
                    break
                continue
            page_capped = False
            try:
                remaining = _remaining(reply_end)
                page_capped = REPLY_PAGE_WAIT < remaining
                page = await asyncio.wait_for(page.next(), timeout=min(REPLY_PAGE_WAIT, remaining))
            except (TimeoutError, asyncio.TimeoutError):
                incomplete = (f"a reply page did not respond within {REPLY_PAGE_WAIT:g}s; remaining replies not loaded"
                              if page_capped else
                              "replies fetch timed out before completion (comment budget exhausted)")
                return
        reported = getattr(full, "reply_count", 0) or 0
        if reported > len(replies):
            incomplete = f"only {len(replies)} of {reported} reported replies loaded"

    async def run(client_type, tweet_id: str) -> None:
        client = client_type("en-US", timeout=_remaining(end))
        try:
            client.set_cookies(cookies_dict)
            await asyncio.wait_for(fetch(client, tweet_id), timeout=_remaining(end))
        finally:
            await client.http.aclose()

    try:
        _remaining(end)
        safe_url = validate_twitter_url(url)
        tweet_id = _tweet_id(safe_url)
        cookies_dict = load_twitter_cookies(cookies)
        from xkit import Client
        asyncio.run(run(Client, tweet_id))
    except Exception as exc:
        if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
            error = "Twitter scrape timed out before completion (deadline exhausted)"
        elif isinstance(exc, ImportError):
            error = "XKit-py unavailable; reinstall multi-search-mcp with its dependencies"
        else:
            error = scrub_twitter_error(exc, cookies_dict)
        if not body:
            return {"url": safe_url, "error": error}
        incomplete = f"replies fetch failed: {error}"

    chunks = [metadata, body]
    if replies:
        chunks.extend(["**💬 Top replies:**", "\n".join(replies)])
    if incomplete:
        chunks.append(f"_Replies incomplete: {incomplete}_")
    markdown = "\n\n".join(chunks)
    # As with other scrapers, truncated concerns returned text cropping.
    # Known omissions from the remote discussion are stated in the Markdown.
    return {"url": safe_url, "title": title, "markdown": markdown,
            "length": len(markdown), "via": "twitter", "truncated": False}
