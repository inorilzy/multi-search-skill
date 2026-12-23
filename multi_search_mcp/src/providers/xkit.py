"""Cookie loading and error redaction shared by X search and detail fetching."""
import errno
import json
import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path

from ..support.home import app_data_dir, expand_user_path, resolve_home
from ..support.secrets import scrub_secrets


_CRED_RE = re.compile(
    r"(auth_token|ct0|kdt|guest_id|twid|personalization_id|att)=[A-Za-z0-9%_+\-./]+",
    re.I,
)


class TwitterCookiesMissing(ValueError):
    """The Twitter cookie file does not exist (the source is not configured)."""


DEFAULT_TWITTER_COOKIES_PATH = "~/.mcp-twikit/cookies.json"
MAX_COOKIES_FILE_BYTES = 65_536


def _read_cookie_file_bytes(path: str) -> bytes:
    """Read a regular, non-link cookie file without blocking, capped at 64 KiB."""
    try:
        meta = os.lstat(path)
    except FileNotFoundError:
        raise TwitterCookiesMissing(f"cookies file not found: {_display_path(path)}") from None
    except OSError as exc:
        raise ValueError(f"cookies load failed: {scrub_twitter_error(exc)}") from None

    reparse_attr = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if (
        stat.S_ISLNK(meta.st_mode)
        or (getattr(meta, "st_file_attributes", 0) & reparse_attr)
        or not stat.S_ISREG(meta.st_mode)
    ):
        raise ValueError("cookies file must be a regular file")

    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise TwitterCookiesMissing(f"cookies file not found: {_display_path(path)}") from None
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.EISDIR}:
            raise ValueError("cookies file must be a regular file") from None
        raise ValueError(f"cookies load failed: {scrub_twitter_error(exc)}") from None

    try:
        opened = os.fstat(fd)
        if (
            not stat.S_ISREG(opened.st_mode)
            or (getattr(opened, "st_file_attributes", 0) & reparse_attr)
        ):
            raise ValueError("cookies file must be a regular file")
        chunks: list[bytes] = []
        total = 0
        limit = MAX_COOKIES_FILE_BYTES + 1
        while total < limit:
            chunk = os.read(fd, limit - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
    except ValueError:
        raise
    except OSError as exc:
        raise ValueError(f"cookies load failed: {scrub_twitter_error(exc)}") from None
    finally:
        os.close(fd)

    data = b"".join(chunks)
    if len(data) > MAX_COOKIES_FILE_BYTES:
        raise ValueError("cookies file exceeds 64 KiB limit")
    return data


def _effective_home() -> str:
    """Return the resolved home directory string, or ``""`` when unavailable."""
    try:
        return str(resolve_home())
    except RuntimeError:
        return ""


def resolve_twitter_cookies_path(path: str | os.PathLike[str] | None = "") -> str:
    """Resolve a Twitter cookie file reference, expanding ``~`` consistently.

    Empty or whitespace-only values fall back to ``~/.mcp-twikit/cookies.json``.
    """
    if path is None:
        candidate = ""
    else:
        raw = os.fspath(path)
        if isinstance(raw, bytes):
            raw = os.fsdecode(raw)
        candidate = raw.strip()
    return str(expand_user_path(candidate or DEFAULT_TWITTER_COOKIES_PATH))


def _display_path(path) -> str:
    """Shorten a path under the home directory so errors do not leak it."""
    value = os.fspath(path)
    home = _effective_home()
    if home and home not in {"~", os.sep}:
        home_path = os.path.normpath(home)
        candidate = os.path.normpath(value)
        if candidate == home_path:
            return "~"
        prefix = home_path.rstrip(os.sep) + os.sep
        if candidate.startswith(prefix):
            return "~" + candidate[len(home_path):]
    return value


def scrub_twitter_error(error, cookies=None) -> str:
    message = str(error) or type(error).__name__
    home = _effective_home()
    if home and home not in {"~", os.sep}:
        message = message.replace(home, "~")
    return scrub_secrets(_CRED_RE.sub(r"\1=<redacted>", message), cookies, limit=300)


def _domain_priority(domain: str) -> int | None:
    if not domain:
        return 1
    host = domain.lstrip(".").lower()
    if host == "x.com" or host.endswith(".x.com"):
        return 2
    if host == "twitter.com" or host.endswith(".twitter.com"):
        return 0
    return None


def _normalize_cookie_list(entries: list) -> dict[str, str]:
    normalized: dict[str, str] = {}
    priorities: dict[str, int] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(scrub_twitter_error("cookies list entries must be JSON objects"))
        if "name" not in entry or "value" not in entry:
            raise ValueError(scrub_twitter_error("cookies list entries must include name and value"))
        name = entry["name"]
        value = entry["value"]
        if not isinstance(name, str) or not name.strip() or not isinstance(value, str):
            raise ValueError(scrub_twitter_error("cookies list entries must include string name and value"))
        if "domain" in entry:
            domain = entry["domain"]
            if not isinstance(domain, str):
                raise ValueError(scrub_twitter_error("cookies list entry domain must be a string"))
        else:
            domain = ""
        priority = _domain_priority(domain)
        if priority is None:
            continue
        prev = priorities.get(name)
        if prev is None or priority >= prev:
            normalized[name] = value
            priorities[name] = priority
    return normalized


def _normalize_cookies(loaded) -> dict:
    if isinstance(loaded, dict) and "cookies" in loaded and "auth_token" not in loaded:
        loaded = loaded["cookies"]
    if isinstance(loaded, list):
        normalized = _normalize_cookie_list(loaded)
    elif isinstance(loaded, dict):
        normalized = loaded
    else:
        raise ValueError(scrub_twitter_error("cookies must be a JSON object or list"))
    if not all(
        isinstance(normalized.get(key), str) and normalized[key].strip()
        for key in ("auth_token", "ct0")
    ):
        raise TwitterCookiesMissing(scrub_twitter_error("cookies missing required credentials"))
    return normalized


def load_twitter_cookies(cookies: dict | list | str | os.PathLike[str] = "") -> dict:
    if isinstance(cookies, dict) and not cookies:
        # Callers/tests pass an explicit empty dict to bypass disk loading.
        return cookies
    if isinstance(cookies, (dict, list)):
        return _normalize_cookies(cookies)
    path = resolve_twitter_cookies_path(cookies)
    raw = _read_cookie_file_bytes(path)
    try:
        # utf-8-sig tolerates the BOM that PowerShell/Notepad prepend.
        loaded = json.loads(raw.decode("utf-8-sig"))
    except Exception as exc:
        raise ValueError(f"cookies load failed: {scrub_twitter_error(exc)}") from None
    return _normalize_cookies(loaded)


# Chrome login (design §8) stores the cookies inline in keys.json's twitter
# entry, and a plaintext-free metadata record beside it.
TWITTER_SESSION_FIELDS = (
    "source", "screen_name", "user_id", "name", "verified_at", "status",
    "auth_token_fp", "ct0_fp", "auth_token_expires_at",
)


def twitter_session_path(environ: Mapping[str, str] | None = None) -> Path:
    return app_data_dir(environ) / "twitter-session.json"


def read_twitter_session() -> dict | None:
    """Return the session metadata object, or None when absent or unreadable."""
    path = twitter_session_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return {key: data.get(key) for key in TWITTER_SESSION_FIELDS}


def write_twitter_session(record: dict) -> None:
    """Atomically write the metadata (0600); unknown keys are dropped, so a
    caller can never persist a cookie value through this file."""
    from ..state.keys import write_keys_file_atomic

    write_keys_file_atomic(twitter_session_path(), {key: record.get(key) for key in TWITTER_SESSION_FIELDS})
