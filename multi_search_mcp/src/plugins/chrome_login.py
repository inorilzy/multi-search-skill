"""Complete Chrome session login without exposing browser credentials to the UI."""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import TextIO

from . import oauth, oauth_store
from .base import BalanceContext


def _port() -> int:
    try:
        value = int(os.environ.get("MULTI_SEARCH_CHROME_DEBUG_PORT", "9222"))
        if not 1024 <= value <= 65535:
            raise ValueError
        return value
    except (TypeError, ValueError):
        raise oauth.OAuthFlowError("Chrome 会话共享端口无效，须为 1024–65535。", kind="invalid") from None


def _verify(provider: str, cookie: str, deadline: float) -> dict:
    context = BalanceContext(timeout=10, deadline=deadline)
    if provider == "brave":
        from .builtin.brave_dashboard import fetch_dashboard
    else:
        from .builtin.exa_dashboard import fetch_dashboard
    return fetch_dashboard(cookie, context)


_X_VERIFY_FAILED = "X 登录会话验证失败，请确认 Chrome 中已登录 x.com 后重试；原有 Cookie 文件未覆盖。"
_X_STORAGE_FAILED = "无法保存 X 登录会话，请检查本地凭据存储后重试。"
_X_PATH_CONFLICT = "设置中的 Cookie 路径指向其他文件，本次登录要在设置或桌面端切换后才生效。"


def _verify_twitter(cookies: dict, deadline: float) -> dict:
    """Return the account behind the cookies; any failure is one fixed message."""
    try:
        import asyncio
        from xkit import Client  # type: ignore

        timeout = max(0.001, min(20.0, deadline - time.monotonic()))

        async def run():
            client = Client("en-US", timeout=timeout)
            try:
                client.set_cookies(cookies)
                return await asyncio.wait_for(client.user(), timeout=timeout)
            finally:
                await client.http.aclose()

        user = asyncio.run(run())
        screen_name, user_id = getattr(user, "screen_name", None), getattr(user, "id", None)
        if not isinstance(screen_name, str) or not screen_name or user_id in (None, ""):
            raise ValueError
        name = getattr(user, "name", None)
        return {"screen_name": screen_name, "user_id": str(user_id), "name": name if isinstance(name, str) else None}
    except Exception:  # The response or transport error may echo cookie values.
        raise oauth.OAuthFlowError(_X_VERIFY_FAILED, kind="verification") from None


def _points_elsewhere(value, managed: Path) -> bool:
    if not value:
        return False
    actual = os.path.normcase(os.path.abspath(os.path.expanduser(str(value))))
    return actual != os.path.normcase(os.path.abspath(managed))


def _save_twitter(record: dict, deadline: float, cancellation, waiting) -> tuple[str, bool]:
    """Verify, then persist cookies, the keys.json reference and the metadata."""
    from ..providers import xkit
    from ..state import runtime
    from ..state.key_state import key_fingerprint
    from ..state.keys import default_keys_file, write_keys_file_atomic
    from ..support.config import config_str
    from .chrome_session import ChromeSessionCancelled
    from .login import _read_keys_for_write

    try:
        cookies = xkit.load_twitter_cookies(dict(record["cookies"]))
    except ValueError:
        raise oauth.OAuthFlowError(_X_VERIFY_FAILED, kind="verification") from None
    waiting("已取得 X 登录会话，正在验证账号。")
    account = _verify_twitter(cookies, deadline)
    if cancellation.is_set():
        raise ChromeSessionCancelled()
    managed = xkit.managed_twitter_cookies_path()
    try:
        setting = config_str(runtime.load_config_safe(None), "twitter_cookies_path")
        conflict = (_points_elsewhere(os.environ.get("TWITTER_COOKIES_PATH"), managed)
                    or _points_elsewhere(setting, managed))
    except ValueError:
        conflict = True  # An unreadable config may point anywhere; leave keys.json alone.
    try:
        keys_path = default_keys_file()
        keys = None if conflict else _read_keys_for_write(keys_path)
        write_keys_file_atomic(managed, cookies)
        if keys is not None and keys.get("twitter") != str(managed):
            keys["twitter"] = str(managed)
            write_keys_file_atomic(keys_path, keys)
        xkit.write_twitter_session({
            "source": "chrome", **account, "verified_at": int(time.time()), "status": "valid",
            "auth_token_fp": key_fingerprint(cookies["auth_token"]), "ct0_fp": key_fingerprint(cookies["ct0"]),
            "auth_token_expires_at": record.get("expires", {}).get("auth_token"),
        })
    except (ValueError, OSError):
        raise oauth.OAuthFlowError(_X_STORAGE_FAILED, kind="storage") from None
    message = f"已从 Chrome 保存 X 登录会话：@{account['screen_name']}"
    if conflict:
        message = f"{message}。{_X_PATH_CONFLICT}"
    return message, conflict


class _Cancellation:
    def __init__(self, stdin: TextIO | None):
        self.stdin = oauth._watched_stdin(stdin)

    def is_set(self) -> bool:
        return oauth._stdin_closed(self.stdin)


def login(provider: str, entry: str, *, timeout: float = 300, stdin: TextIO | None = None, emit=None) -> dict:
    from .chrome_session import ChromeSessionCancelled, ChromeSessionError, capture_session

    emit = emit or (lambda event: None)
    cancellation = _Cancellation(stdin)
    deadline = time.monotonic() + timeout
    previous = ""

    def waiting(message: str) -> None:
        nonlocal previous
        if message != previous:
            emit({"event": "waiting", "message": message})
            previous = message

    try:
        waiting("请在 Chrome 允许连接；随后会在现有 Chrome 中打开服务商页面，复用已有登录。")
        record = capture_session(provider, port=_port(), timeout=timeout,
                                 cancel_event=cancellation, on_wait=waiting)
        if cancellation.is_set():
            raise ChromeSessionCancelled()
        if provider == "twitter":
            message, conflict = _save_twitter(record, deadline, cancellation, waiting)
            emit({"event": "complete", "provider": provider, "credential": entry,
                  "message": message, "path_conflict": conflict})
            return {"ok": True, "exit_code": 0, "provider": provider, "credential": entry}
        waiting("已取得此服务商的登录会话，正在验证额度查询。")
        from .builtin.exa_dashboard import DashboardUnavailable as ExaDashboardUnavailable
        limited = False
        data = None
        try:
            data = _verify(provider, record["cookie_header"], deadline)
        except ExaDashboardUnavailable as exc:
            if exc.kind != "rate_limit":
                raise
            # A quota cooldown does not invalidate the session captured from the logged-in page.
            limited = True
        if cancellation.is_set():
            raise ChromeSessionCancelled()

        previous_record = oauth_store.read_oauth_file().get(entry, {})
        if not isinstance(previous_record, dict):
            raise oauth_store.OAuthStoreError("后台登录记录格式无效，未覆盖。")
        saved_record = {**previous_record, **record}
        profile = None
        if provider == "brave":
            from .builtin import brave_dashboard
            # Only the login owns this captured session; quota refreshes never rewrite it.
            saved_record.pop("profile", None)
            if isinstance(data, dict):
                profile = brave_dashboard._profile(data.get("profile"), brave_dashboard._cookie_secrets(record["cookie_header"]))
            if profile:
                saved_record["profile"] = profile
        oauth_store.set_entry(entry, saved_record)
        notice = None
        if provider == "brave" and isinstance(data, dict):
            waiting("额度查询已验证，正在读取此账号的搜索 Key。")
            try:
                account = brave_dashboard.sync_account(profile, oauth_store.balance_credential_ref(entry, saved_record)) if profile else None
                notice = brave_dashboard.link_account_keys(record["cookie_header"], BalanceContext(timeout=10, deadline=deadline),
                                                           account["id"] if account else None)
            except (ValueError, OSError):
                raise oauth.OAuthFlowError("Chrome 会话已保存，但账号资料保存失败；请检查本地凭据存储后重试。", kind="storage") from None
        if provider == "exa" and isinstance(data, dict):
            from .builtin import exa_dashboard
            waiting("额度查询已验证，正在读取此账号的资料与搜索 Key。")
            try:
                _, notice = exa_dashboard.sync_account(BalanceContext(timeout=10, deadline=deadline),
                                                       oauth_store.balance_credential_ref(entry, saved_record))
            except (ValueError, OSError):
                raise oauth.OAuthFlowError("Chrome 会话已保存，但账号资料保存失败；请检查本地凭据存储后重试。", kind="storage") from None
        message = ("已从 Chrome 保存登录会话；额度接口暂时限流，请稍后刷新。" if limited
                   else "已从 Chrome 保存此服务商的登录会话，额度查询已验证。")
        if notice:
            message = f"{message}{notice}"
        emit({"event": "complete", "provider": provider, "credential": entry, "message": message})
        return {"ok": True, "exit_code": 0, "provider": provider, "credential": entry}
    except (ChromeSessionCancelled, oauth.OAuthCancelled, KeyboardInterrupt):
        emit({"event": "error", "error_kind": "cancelled", "message": "登录已取消。"})
    except ChromeSessionError as exc:
        emit({"event": "error", "error_kind": "browser", "message": str(exc)})
    except oauth.OAuthFlowError as exc:
        emit({"event": "error", "error_kind": exc.kind, "message": exc.message})
    except oauth_store.OAuthStoreError:
        emit({"event": "error", "error_kind": "storage", "message": "无法保存登录会话，原有凭据未覆盖。"})
    except Exception:  # Provider and browser bodies may contain secrets; never echo an arbitrary exception.
        emit({"event": "error", "error_kind": "verification",
              "message": "Chrome 会话暂时无法通过额度查询验证；请确认控制台已登录后重试。"})
    return {"ok": False, "exit_code": 1}
