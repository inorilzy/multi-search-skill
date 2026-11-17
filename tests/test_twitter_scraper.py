"""X detail fetching: real XKit text fields, partial replies, and URL safety."""
import asyncio
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:  # xkit-py provides twikit; the suite must still load without the optional dependency.
    from twikit.tweet import Tweet
except ImportError:  # pragma: no cover - exercised by installs without xkit-py
    Tweet = None

from multi_search_mcp.src.scrape.scrapers import twitter

TWIKIT_AVAILABLE = Tweet is not None
REQUIRES_TWIKIT = unittest.skipUnless(
    TWIKIT_AVAILABLE, "twikit (installed with xkit-py) is not available",
)

URL = "https://x.com/fixture/status/12345"
COOKIES = {"auth_token": "fixture-token", "ct0": "fixture-csrf"}

def tweet(text="Ordinary post", *, note=None, replies=None, reply_count=0):
    # Use the installed library's properties: legacy text and note text really
    # differ here, so reading Tweet.text would fail the long-post regression.
    data = {"rest_id": "12345", "legacy": {
        "full_text": text, "reply_count": reply_count, "favorite_count": 7, "retweet_count": 3,
    }}
    if note is not None:
        data["note_tweet"] = {"note_tweet_results": {"result": {"text": note}}}
    result = Tweet(None, data, SimpleNamespace(screen_name="fixture"))
    result.replies = replies
    return result

def rest_id_response(text, *, reply_count=0):
    """A minimal TweetResultByRestId payload in the shape X returns."""
    return {"data": {"tweetResult": {"result": {
        "__typename": "Tweet", "rest_id": "12345",
        "core": {"user_results": {"result": {"rest_id": "1", "legacy": {"screen_name": "fixture"}}}},
        "legacy": {"full_text": text, "reply_count": reply_count, "favorite_count": 7, "retweet_count": 3},
    }}}}

class Page(list):
    def __init__(self, rows, next_page=None, *, error=None, delay=0, cursor=None):
        super().__init__(rows)
        self.next_cursor = cursor or ("next" if next_page is not None or error or delay else None)
        self.next_calls = 0
        self.next_page, self.error, self.delay = next_page, error, delay

    async def next(self):
        self.next_calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.next_page

def client_fixture(full=None):
    return SimpleNamespace(
        get_tweet_by_id=mock.AsyncMock(return_value=full or tweet()),
        set_cookies=mock.Mock(), http=SimpleNamespace(aclose=mock.AsyncMock()),
    )

@REQUIRES_TWIKIT
class TwitterScraperTests(unittest.TestCase):
    def fetch(self, full=None, *, client=None, **kwargs):
        client = client or client_fixture(full)
        factory = mock.Mock(return_value=client)
        kwargs.setdefault("cookies", COOKIES)
        with mock.patch.dict(sys.modules, {"xkit": SimpleNamespace(Client=factory)}):
            result = twitter.scrape_url_twitter(kwargs.pop("url", URL), **kwargs)
        return result, client, factory

    def test_long_post_and_reply_use_real_xkit_full_text_without_cropping(self):
        body = "Long post\n" + "正文 " * 1000 + "\nOriginal post tail"
        reply_body = "Long reply\n" + "comment " * 600 + "\nOriginal reply tail"
        reply = tweet("Reply preview…", note=reply_body)
        full = tweet("Post preview…", note=body, replies=[reply], reply_count=1)
        self.assertNotEqual(full.text, full.full_text)
        self.assertNotEqual(reply.text, reply.full_text)
        result, client, _factory = self.fetch(full)
        self.assertNotIn("error", result)
        self.assertIn(body, result["markdown"])
        self.assertIn(reply_body, result["markdown"])
        self.assertNotIn("preview…", result["markdown"])
        self.assertNotIn("Replies incomplete", result["markdown"])
        self.assertEqual(result["length"], len(result["markdown"]))
        self.assertEqual(result["via"], "twitter")
        self.assertFalse(result["truncated"])
        client.get_tweet_by_id.assert_awaited_once_with("12345")
        client.http.aclose.assert_awaited_once()

    def test_ordinary_post_without_note_retains_body(self):
        result, _client, _factory = self.fetch(tweet("Ordinary body\nSecond line"))
        self.assertIn("Ordinary body\nSecond line", result["markdown"])
        self.assertIn(f"[Original post]({URL}) · @fixture · ♥7 · 🔁3 · 💬0", result["markdown"])
        self.assertEqual(result["title"], "@fixture: Ordinary body")
        self.assertFalse(result["truncated"])

    def test_comments_follow_next_cursor_until_terminal_page(self):
        last = Page([tweet("Second reply")])
        first = Page([tweet("First reply")], next_page=last)
        result, _client, _factory = self.fetch(tweet(replies=first, reply_count=2))
        self.assertIn("First reply", result["markdown"])
        self.assertIn("Second reply", result["markdown"])
        self.assertNotIn("Replies incomplete", result["markdown"])
        self.assertEqual(first.next_calls, 1)
        self.assertEqual(last.next_calls, 0)

    def test_reply_limit_marks_known_omissions_but_not_exact_terminal_twenty(self):
        for count, cursor in ((20, None), (21, None), (20, "more")):
            with self.subTest(count=count, cursor=cursor):
                page = Page([tweet(f"Reply number {index}") for index in range(count)], cursor=cursor)
                result, _client, _factory = self.fetch(tweet(replies=page, reply_count=count))
                self.assertEqual(result["markdown"].count("  - @fixture"), 20)
                self.assertEqual("Replies incomplete" in result["markdown"], bool(count > 20 or cursor))
                self.assertEqual(page.next_calls, 0)
                self.assertFalse(result["truncated"])

    def test_limit_applies_across_pages(self):
        second = Page([tweet(f"Later reply {index}") for index in range(10)])
        first = Page([tweet(f"Early reply {index}") for index in range(15)], next_page=second)
        result, _client, _factory = self.fetch(tweet(replies=first, reply_count=25))
        self.assertEqual(result["markdown"].count("  - @fixture"), 20)
        self.assertIn("Later reply 4", result["markdown"])
        self.assertNotIn("Later reply 5", result["markdown"])
        self.assertIn("replies limit 20 reached", result["markdown"])

    def test_failed_page_retains_acquired_text_and_scrubs_cookie_values(self):
        page = Page([tweet("Acquired reply")], error=RuntimeError(
            "failed auth_token=fixture-token; csrf fixture-csrf"))
        result, client, _factory = self.fetch(tweet("Acquired body", replies=page))
        self.assertNotIn("error", result)
        self.assertIn("Acquired body", result["markdown"])
        self.assertIn("Acquired reply", result["markdown"])
        self.assertIn("Replies incomplete", result["markdown"])
        self.assertNotIn("fixture-token", str(result))
        self.assertNotIn("fixture-csrf", str(result))
        self.assertFalse(result["truncated"])
        client.http.aclose.assert_awaited_once()

    def test_page_timeout_preserves_acquired_content_and_closes_session(self):
        page = Page([tweet("Reply before timeout")], delay=1)
        result, client, _factory = self.fetch(tweet("Body before timeout", replies=page), timeout=0.3)
        self.assertIn("Body before timeout", result["markdown"])
        self.assertIn("Reply before timeout", result["markdown"])
        self.assertIn("Replies incomplete", result["markdown"])
        self.assertIn("timed out", result["markdown"])
        self.assertIn("comment budget exhausted", result["markdown"])
        self.assertFalse(result["truncated"])
        client.http.aclose.assert_awaited_once()

    def test_comment_timeout_reserves_cleanup_time_after_detail(self):
        real_wait_for = asyncio.wait_for
        # Cleanup reserves at least 0.25s, otherwise 15% of the remaining
        # budget up to 1s; budgets below the minimum cannot fetch another page.
        for timeout, detail_time, expected in (
            # A 10s budget would allow 9s, but one reply page is capped at REPLY_PAGE_WAIT.
            (1, 0, 0.75), (4, 0, 3.4), (10, 0, twitter.REPLY_PAGE_WAIT),
            (10, 6, 3.4), (1, 0.8, None), (0.25, 0, None),
        ):
            with self.subTest(timeout=timeout, detail_time=detail_time):
                clock = [100.0]
                timeouts = []
                page = Page([tweet("First reply")], next_page=Page([]))
                full = tweet("Acquired body", replies=page)
                client = client_fixture(full)

                async def detail(_id):
                    clock[0] += detail_time
                    return full

                async def capture_wait_for(awaitable, timeout):
                    timeouts.append(timeout)
                    return await real_wait_for(awaitable, timeout)

                client.get_tweet_by_id.side_effect = detail
                with mock.patch.object(twitter, "time", SimpleNamespace(monotonic=lambda: clock[0])), \
                     mock.patch.object(twitter.asyncio, "wait_for", side_effect=capture_wait_for):
                    result, _client, _factory = self.fetch(client=client, timeout=timeout)
                self.assertNotIn("error", result)
                self.assertAlmostEqual(timeouts[0], timeout)
                self.assertIn("Acquired body", result["markdown"])
                self.assertIn("First reply", result["markdown"])
                if expected is None:
                    self.assertEqual(len(timeouts), 1)
                    self.assertEqual(page.next_calls, 0)
                    self.assertIn("comment budget exhausted", result["markdown"])
                else:
                    self.assertEqual(len(timeouts), 2)
                    self.assertAlmostEqual(timeouts[1], expected)
                    self.assertEqual(page.next_calls, 1)
                client.http.aclose.assert_awaited_once()

    def test_reported_reply_count_and_missing_next_page_are_marked(self):
        for page, reported in ((None, 3), (Page([tweet("One reply")]), 2),
                               (Page([tweet("One reply")], cursor="more"), 2)):
            with self.subTest(reported=reported, has_page=page is not None):
                result, _client, _factory = self.fetch(tweet(replies=page, reply_count=reported))
                self.assertIn("Replies incomplete", result["markdown"])

    def test_all_reported_replies_loaded_gives_a_dangling_cursor_only_a_short_wait(self):
        # Real X threads keep a next cursor after the last reply, and that page can hang
        # until the deadline. Once every reported reply is loaded, a missing, empty, slow
        # or failing next page means the thread is complete, not "incomplete".
        for label, cursor_page in (
            ("empty", Page([tweet(f"Reply {i}") for i in range(4)], cursor="more")),
            ("slow", Page([tweet(f"Reply {i}") for i in range(4)], cursor="more", delay=5)),
            ("error", Page([tweet(f"Reply {i}") for i in range(4)], error=RuntimeError("boom"))),
        ):
            with self.subTest(label):
                started = time.monotonic()
                result, _client, _factory = self.fetch(tweet(replies=cursor_page, reply_count=4))
                self.assertLess(time.monotonic() - started, twitter.SETTLED_PAGE_WAIT + 1)
                self.assertEqual(result["markdown"].count("  - @fixture"), 4)
                self.assertNotIn("Replies incomplete", result["markdown"])
                self.assertEqual(cursor_page.next_calls, 1)

    def test_replies_beyond_the_reported_count_are_still_collected(self):
        # reply_count can undercount; a next page that does arrive in time is used.
        extra = Page([tweet("Extra reply")])
        page = Page([tweet(f"Reply {i}") for i in range(2)], next_page=extra)
        result, _client, _factory = self.fetch(tweet(replies=page, reply_count=2))
        self.assertIn("Extra reply", result["markdown"])
        self.assertNotIn("Replies incomplete", result["markdown"])

    def test_pagination_shares_one_overall_timeout(self):
        clock = [100.0]
        timeouts = []
        real_wait_for = asyncio.wait_for
        last = Page([tweet("Reply beyond the deadline")])
        second = Page([tweet("Reply inside the deadline")], next_page=last)
        first = Page([tweet("First reply")], next_page=second)

        async def capture_wait_for(awaitable, timeout):
            timeouts.append(timeout)
            # Each page takes 0.5s. Only the first fits the shared 0.75s
            # reply budget; a fresh budget per page would fetch both.
            if len(timeouts) > 1:
                clock[0] += min(0.5, timeout)
                if timeout < 0.5:
                    awaitable.close()
                    raise asyncio.TimeoutError
            return await real_wait_for(awaitable, timeout)

        with mock.patch.object(twitter, "time", SimpleNamespace(monotonic=lambda: clock[0])), \
             mock.patch.object(twitter.asyncio, "wait_for", side_effect=capture_wait_for):
            result, client, _factory = self.fetch(tweet(replies=first), timeout=1)
        self.assertEqual(timeouts, [1, 0.75, 0.25])
        self.assertIn("Reply inside the deadline", result["markdown"])
        self.assertNotIn("Reply beyond the deadline", result["markdown"])
        self.assertIn("timed out", result["markdown"])
        client.http.aclose.assert_awaited_once()

    def test_reply_pages_have_a_per_page_cap_and_a_total_budget_under_a_long_timeout(self):
        # A real run spent 59s of a 60s scrape budget waiting on one reply page, and the
        # whole search waited for it. Each page gets REPLY_PAGE_WAIT and all pagination
        # REPLY_BUDGET, however long the scrape timeout is.
        clock = [100.0]
        timeouts = []
        real_wait_for = asyncio.wait_for
        pages = [Page([tweet("Reply 3")])]
        for index in (2, 1):
            pages.insert(0, Page([tweet(f"Reply {index}")], next_page=pages[0]))

        async def capture_wait_for(awaitable, timeout):
            timeouts.append(timeout)
            if len(timeouts) > 1:  # pagination calls; each page takes 4s
                clock[0] += min(4, timeout)
                if timeout < 4:
                    awaitable.close()
                    raise asyncio.TimeoutError
            return await real_wait_for(awaitable, timeout)

        with mock.patch.object(twitter, "time", SimpleNamespace(monotonic=lambda: clock[0])), \
             mock.patch.object(twitter.asyncio, "wait_for", side_effect=capture_wait_for):
            result, client, _factory = self.fetch(tweet(replies=Page([tweet("Reply 0")], next_page=pages[0]),
                                                        reply_count=9), timeout=60)
        # The whole fetch, then pages: 5s, 5s, then the 2s left of the 10s budget.
        self.assertEqual(timeouts, [60, twitter.REPLY_PAGE_WAIT, twitter.REPLY_PAGE_WAIT, 2])
        self.assertIn("Reply 2", result["markdown"])
        self.assertNotIn("Reply 3", result["markdown"])
        self.assertIn("comment budget exhausted", result["markdown"])
        client.http.aclose.assert_awaited_once()

    def test_a_hanging_reply_page_stops_after_the_per_page_wait(self):
        page = Page([tweet(f"Reply {i}") for i in range(3)], cursor="more", delay=30)
        started = time.monotonic()
        with mock.patch.object(twitter, "REPLY_PAGE_WAIT", 0.2):
            result, _client, _factory = self.fetch(tweet(replies=page, reply_count=9), timeout=60)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(result["markdown"].count("  - @fixture"), 3)
        self.assertIn("a reply page did not respond", result["markdown"])
        self.assertEqual(page.next_calls, 1)

    def test_initial_detail_failure_is_error_and_closes_session(self):
        client = client_fixture()
        client.get_tweet_by_id.side_effect = RuntimeError("auth_token=fixture-token fixture-csrf")
        result, _client, _factory = self.fetch(client=client)
        self.assertIn("error", result)
        self.assertNotIn("markdown", result)
        self.assertNotIn("fixture-token", str(result))
        self.assertNotIn("fixture-csrf", str(result))
        client.http.aclose.assert_awaited_once()

    def test_rate_limited_detail_falls_back_to_post_text_without_replies(self):
        # TweetDetail (post + replies) and TweetResultByRestId (post only) have separate
        # X quotas; a 429 on the first must not lose the post body.
        client = client_fixture()
        client.get_tweet_by_id.side_effect = RuntimeError('status: 429, message: "Request failed."')
        client.gql = SimpleNamespace(tweet_result_by_rest_id=mock.AsyncMock(
            return_value=(rest_id_response("Fallback post body", reply_count=5), None)))
        result, _client, _factory = self.fetch(client=client)
        self.assertNotIn("error", result)
        self.assertEqual(result["via"], "twitter")
        self.assertEqual(result["title"], "@fixture: Fallback post body")
        self.assertIn("Fallback post body", result["markdown"])
        self.assertIn("💬5", result["markdown"])
        self.assertIn("Replies incomplete: replies not loaded: X rate limited the post-detail request (429)",
                      result["markdown"])
        self.assertNotIn("Top replies", result["markdown"])
        client.gql.tweet_result_by_rest_id.assert_awaited_once_with("12345")
        client.http.aclose.assert_awaited_once()

    def test_failed_fallback_reports_the_original_detail_error(self):
        client = client_fixture()
        client.get_tweet_by_id.side_effect = RuntimeError('status: 429, message: "Request failed." fixture-token')
        client.gql = SimpleNamespace(tweet_result_by_rest_id=mock.AsyncMock(side_effect=RuntimeError("fallback down")))
        result, _client, _factory = self.fetch(client=client)
        self.assertIn("429", result["error"])
        self.assertNotIn("fallback down", result["error"])
        self.assertNotIn("fixture-token", result["error"])
        self.assertNotIn("markdown", result)
        client.http.aclose.assert_awaited_once()

    def test_cli_reports_an_x_429_fetch_failure_as_rate_limit(self):
        import io
        from multi_search_mcp import cli
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli, "run_fetch_source",
                               side_effect=ValueError('status: 429, message: "Request failed."')):
            code = cli.main(["fetch", "--url", URL, "--format", "json", "--no-state"], stdout=out, stderr=err)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue())["error_type"], "rate_limit")

    def test_initial_detail_timeout_is_error(self):
        async def delayed(_id):
            await asyncio.sleep(1)
        client = client_fixture()
        client.get_tweet_by_id.side_effect = delayed
        result, _client, _factory = self.fetch(client=client, timeout=0.05)
        self.assertIn("timed out", result["error"])
        self.assertNotIn("markdown", result)
        client.http.aclose.assert_awaited_once()

    def test_empty_body_is_error_even_when_replies_exist(self):
        for text in ("", " \n\t", None):
            with self.subTest(text=text):
                result, client, _factory = self.fetch(tweet(text, replies=[tweet("A reply")]))
                self.assertIn("empty", result["error"])
                self.assertNotIn("markdown", result)
                client.http.aclose.assert_awaited_once()

    def test_empty_reply_marks_incomplete_without_losing_post(self):
        result, _client, _factory = self.fetch(tweet("Main body", replies=[tweet("")]))
        self.assertIn("Main body", result["markdown"])
        self.assertIn("Replies incomplete", result["markdown"])

    def test_request_timeout_uses_smaller_deadline(self):
        result, client, factory = self.fetch(timeout=60, deadline=time.monotonic()+10)
        self.assertNotIn("error", result)
        self.assertGreater(factory.call_args.kwargs["timeout"], 9)
        self.assertLessEqual(factory.call_args.kwargs["timeout"], 10)
        client.http.aclose.assert_awaited_once()

    def test_expired_deadline_prevents_cookie_loading_and_client_creation(self):
        with mock.patch.object(twitter, "load_twitter_cookies") as load:
            result, _client, factory = self.fetch(deadline=time.monotonic()-1)
        self.assertIn("deadline", result["error"])
        factory.assert_not_called()
        load.assert_not_called()

    def test_cookies_support_dict_explicit_path_and_default_path(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cookies.json"
            path.write_text(json.dumps(COOKIES), encoding="utf-8")
            for cookies in (COOKIES, str(path), ""):
                with self.subTest(cookie_type=type(cookies).__name__), \
                     mock.patch("multi_search_mcp.src.providers.xkit.os.path.expanduser", return_value=str(path)):
                    result, client, _factory = self.fetch(cookies=cookies)
                    self.assertNotIn("error", result)
                    client.set_cookies.assert_called_once_with(COOKIES)

    def test_invalid_cookie_file_does_not_create_client(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cookies.json"
            for content in ("[]", "invalid JSON"):
                path.write_text(content, encoding="utf-8")
                result, _client, factory = self.fetch(cookies=str(path))
                self.assertIn("error", result)
                factory.assert_not_called()

    def test_missing_xkit_is_explicit_installation_error(self):
        with mock.patch.dict(sys.modules, {"xkit": None}):
            result = twitter.scrape_url_twitter(URL, cookies=COOKIES)
        self.assertIn("XKit-py unavailable", result["error"])
        self.assertNotIn("markdown", result)

    def test_cookie_setup_failure_still_closes_session(self):
        client = client_fixture()
        client.set_cookies.side_effect = ValueError("cookie fixture-token invalid")
        result, _client, _factory = self.fetch(client=client)
        self.assertIn("error", result)
        self.assertNotIn("fixture-token", str(result))
        client.get_tweet_by_id.assert_not_called()
        client.http.aclose.assert_awaited_once()

    def test_recognizes_only_explicit_x_and_twitter_domains(self):
        for host in ("x.com", "www.x.com", "mobile.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"):
            self.assertTrue(twitter.is_twitter_url(f"https://{host}/fixture/status/12345"), host)
        for url in ("https://x.com.example.org/a/status/12345", "https://notx.com/a/status/12345",
                    "https://api.x.com/a/status/12345", "https://t.co/id", "ftp://x.com/a/status/12345",
                    "https://[invalid", "https://x.com@evil.example/a/status/12345"):
            self.assertFalse(twitter.is_twitter_url(url), url)

    def test_supported_post_url_variants(self):
        for url in ("https://x.com/fixture/status/12345?lang=en", "https://twitter.com/i/web/status/12345",
                    "https://mobile.twitter.com/i/status/12345", "https://www.x.com/a/status/12345/",
                    "https://x.com/a/status/12345/photo/1", "https://x.com/a/status/12345/video/2?s=20"):
            with self.subTest(url=url):
                result, client, _factory = self.fetch(url=url)
                self.assertNotIn("error", result)
                self.assertEqual(result["url"], url)
                client.get_tweet_by_id.assert_awaited_once_with("12345")

    def test_fixed_xkit_endpoints_do_not_touch_local_dns(self):
        result, client, _factory = self.fetch()
        self.assertNotIn("error", result)
        client.get_tweet_by_id.assert_awaited_once_with("12345")
        client.set_cookies.assert_called_once_with(COOKIES)

    def test_validator_strips_outer_whitespace_without_rewriting_post_url(self):
        url = "https://www.twitter.com:443/fixture/status/12345/photo/1?lang=en"
        self.assertEqual(twitter.validate_twitter_url(f" \n{url}\t "), url)

    def test_unsafe_or_nonpost_urls_never_load_cookies_or_create_client(self):
        cases = ["https://user:password@x.com/a/status/12345",
                 "https://@x.com/a/status/12345",
                 "https://x.com:444/a/status/12345",
                 "https://x.com:bad/a/status/12345",
                 "https://x.com:99999/a/status/12345",
                 "https://x.com/fixture",
                 "https://x.com/search?q=test",
                 "https://x.com/a/status/not-a-number",
                 "https://x.com/a/status/12345/anything",
                 "https://x.com.example.org/a/status/12345",
                 "https://x.com./a/status/12345",
                 "https://127.0.0.1/a/status/12345",
                 "https://x.com/a/status/12\t345",
                 "ftp://x.com/a/status/12345",
                 "https://[invalid/a/status/12345"]
        for url in cases:
            with self.subTest(url=url), mock.patch.object(twitter, "load_twitter_cookies") as load:
                result, _client, factory = self.fetch(url=url)
                self.assertIn("error", result)
                factory.assert_not_called()
                load.assert_not_called()
                with self.assertRaises(twitter.UrlSecurityError):
                    twitter.validate_twitter_url(url)

class TwitterScraperOptionalDependencyTests(unittest.TestCase):
    """Regression: no xkit-py must mean a skip, not a loader error."""

    def test_module_skips_instead_of_failing_when_twikit_is_unavailable(self):
        script = r'''
import io
import sys
import unittest

class NoTwikit:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "twikit" or fullname.startswith("twikit."):
            raise ImportError("twikit is not installed")
        return None

sys.meta_path.insert(0, NoTwikit())
suite = unittest.TestLoader().loadTestsFromName(
    "tests.test_twitter_scraper.TwitterScraperTests",
)
result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)
assert not result.errors, result.errors
assert not result.failures, result.failures
assert result.skipped, "the module must skip its tests instead of failing to import"
print("twikit-skip-ok")
'''
        completed = subprocess.run(
            [sys.executable, "-B", "-c", script],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("twikit-skip-ok", completed.stdout or "")

if __name__ == "__main__":
    unittest.main()
