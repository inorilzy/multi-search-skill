"""Shared user-home and ``~/.multi-search`` directory resolution contract.

Priority (matches desktop Rust ``desktop/src-tauri/src/config_db.rs``):
1. ``USERPROFILE`` if present and non-empty (matches existing ``test_config_db.py``
   and desktop/Rust contracts; prevents POSIX/Windows divergence).
2. ``HOME`` if present and non-empty.
3. ``HOMEDRIVE`` + ``HOMEPATH`` if both are present and non-empty.
4. Fallback to :meth:`pathlib.Path.home` only when all of the above are absent
   or empty (in :func:`resolve_home` / :func:`app_data_dir`).

Decisions and rejected alternatives:
- Do not rely on ``Path.home()`` or ``os.path.expanduser`` directly: on POSIX
  they ignore ``USERPROFILE``, and on Windows they ignore ``HOME`` and raise on
  a cleared environment.
- Do not implicitly migrate data between ``USERPROFILE`` and ``HOME`` when they
  disagree or when the selected directory does not exist; only the existing
  one-time ``~/.search-keys.json`` -> ``~/.multi-search/keys.json`` copy inside
  the single resolved home is kept.
- Do not treat ``load_keys(environ=...)`` as a home-directory override: callers
  routinely pass partial dicts containing only API-key env vars, so resolving
  ``home`` from that dict would break test/process isolation and leak to the OS
  passwd home.
- Explicit path overrides keep their own semantics: ``MULTI_SEARCH_CONFIG_DB``
  and ``MULTI_SEARCH_STATE_DB`` remain literal paths (matching Rust ``PathBuf``),
  while file-path settings/env vars such as ``MULTI_SEARCH_CONFIG`` and
  ``TWITTER_COOKIES_PATH`` expand leading ``~`` via :func:`expand_user_path`.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

APP_DIR_NAME = ".multi-search"


def home_from_environment(env: Mapping[str, str] | None = None) -> Path | None:
    """Resolve the user home purely from environment variables.

    Returns ``None`` when ``USERPROFILE``, ``HOME``, and
    ``HOMEDRIVE``+``HOMEPATH`` are all absent or empty, without consulting
    ``Path.home()`` or touching the filesystem. Non-empty values are returned
    verbatim (matching Rust's ``!v.is_empty()`` check), even if the directory
    does not exist.
    """
    source = os.environ if env is None else env
    home = source.get("USERPROFILE") or source.get("HOME")
    if home:
        return Path(home)
    drive, tail = source.get("HOMEDRIVE"), source.get("HOMEPATH")
    if drive and tail:
        return Path(drive + tail)
    return None


def resolve_home(env: Mapping[str, str] | None = None) -> Path:
    """Resolve the effective user home directory at call time."""
    return home_from_environment(env) or Path.home()


def app_data_dir(env: Mapping[str, str] | None = None) -> Path:
    """Resolve ``~/.multi-search`` at call time using the shared priority."""
    return resolve_home(env) / APP_DIR_NAME


def expand_user_path(path: str | os.PathLike[str], env: Mapping[str, str] | None = None) -> Path:
    """Expand leading ``~`` / ``~/`` / ``~\\`` using the shared home contract.

    Non-tilde paths are preserved verbatim. Cross-user ``~user`` forms and
    environments with no home variables fall back to :func:`os.path.expanduser`.
    """
    raw = os.fspath(path)
    if isinstance(raw, bytes):
        raw = os.fsdecode(raw)
    if raw == "~" or raw.startswith(("~/", "~\\")):
        base = home_from_environment(env)
        if base is not None:
            suffix = raw[2:].lstrip("/\\") if len(raw) > 1 else ""
            return base / suffix if suffix else base
    return Path(os.path.expanduser(raw))
