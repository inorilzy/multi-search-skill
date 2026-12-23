"""Statically disable a Jina key by setting ``exhausted: true`` in the config.

Live key health (cooldown / quota / invalid) is owned by the SQLite key-state
store; this CLI only flips the operator-controlled static opt-out flag in
``~/.multi-search/keys.json`` so a known-dead key never enters rotation.
"""
from __future__ import annotations

import getpass
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from .credential_lock import credential_lock
from .key_state import key_fingerprint, key_id_for
from .keys import KeysError, default_keys_file, write_keys_file_atomic

_FINGERPRINT_RE = re.compile(r"sha256:[0-9a-f]{8}")
_KEY_ID_RE = re.compile(r"jina:[0-9a-f]{16}")

_USAGE = (
    "Usage:\n"
    "  python -m multi_search_mcp.src.state.mark_exhausted --stdin\n"
    "  python -m multi_search_mcp.src.state.mark_exhausted --fingerprint sha256:<8hex>\n"
    "  python -m multi_search_mcp.src.state.mark_exhausted --key-id jina:<16hex>"
)

_MIGRATION_HINT = (
    "Plaintext Jina key arguments are no longer accepted (argv may leak into "
    "process lists and shell history).\n"
    "Use --stdin (reads one line from stdin, no echo on a terminal) or a local "
    "credential reference (--fingerprint sha256:<8hex> or --key-id jina:<16hex>).\n"
    + _USAGE
)


def _mark_config_exhausted(key_to_mark: str) -> bool:
    keys_file = default_keys_file()
    with credential_lock(keys_file, KeysError):
        return _mark_locked(keys_file, key_to_mark)


def _mark_config_exhausted_by_matcher(
    matcher: Callable[[str], bool],
    *,
    reject_ambiguous: bool = False,
) -> bool:
    keys_file = default_keys_file()
    with credential_lock(keys_file, KeysError):
        return _mark_locked(
            keys_file,
            "",
            _matcher=matcher,
            _reject_ambiguous=reject_ambiguous,
        )


def _mark_locked(
    keys_file: Path,
    key_to_mark: str,
    *,
    _matcher: Callable[[str], bool] | None = None,
    _reject_ambiguous: bool = False,
) -> bool:
    if not keys_file.exists():
        return False
    try:
        data = json.loads(keys_file.read_text(encoding="utf-8-sig"))
    except Exception:
        # Distinguish "corrupt file" from "key not found": silently returning
        # False here would tell the user the key was missing when the file is
        # actually unparseable. Reference only the path, never the contents.
        raise KeysError(f"keys file is not valid JSON: {keys_file}") from None
    if not isinstance(data, dict) or not data.get("jina"):
        return False

    matches = (lambda candidate: candidate == key_to_mark) if _matcher is None else _matcher

    if _reject_ambiguous:
        matched_keys: set[str] = set()

        def _collect(val):
            if isinstance(val, str):
                if val and matches(val):
                    matched_keys.add(val)
            elif isinstance(val, dict):
                key = val.get("key")
                if isinstance(key, str) and key and matches(key):
                    matched_keys.add(key)
            elif isinstance(val, list):
                for item in val:
                    _collect(item)

        _collect(data["jina"])
        if len(matched_keys) > 1:
            raise KeysError("ambiguous fingerprint matches multiple Jina keys; use --key-id or --stdin")

    changed = False

    def _mark(val):
        nonlocal changed
        if isinstance(val, str):
            if val and matches(val):
                changed = True
                return {"key": val, "exhausted": True}
            return val
        if isinstance(val, dict):
            key = val.get("key")
            if isinstance(key, str) and key and matches(key) and not val.get("exhausted"):
                val["exhausted"] = True
                changed = True
            return val
        if isinstance(val, list):
            return [_mark(item) for item in val]
        return val

    data["jina"] = _mark(data["jina"])
    if not changed:
        return False
    try:
        # Atomic replace: a crash mid-write must never truncate the only copy of
        # every configured key, and the new file is owner-only on POSIX.
        write_keys_file_atomic(keys_file, data)
        return True
    except Exception:
        return False


def _read_key_from_stdin(stream: TextIO | None = None) -> str:
    """Read one Jina key line from stdin without echoing on a terminal."""
    stream = sys.stdin if stream is None else stream
    if getattr(stream, "isatty", lambda: False)():
        raw = getpass.getpass("Jina API key: ")
    else:
        raw = stream.readline()
    return str(raw or "").strip()


def _parse_ref_arg(args: list[str], flag: str) -> str | None:
    if len(args) == 2 and args[0] == flag:
        return args[1].strip()
    prefix = f"{flag}="
    if len(args) == 1 and args[0].startswith(prefix):
        return args[0][len(prefix):].strip()
    return None


def main(argv: list[str] | None = None, *, stdin: TextIO | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args in (["-h"], ["--help"]):
        print(_USAGE)
        return 0

    if not args or args == ["--stdin"]:
        try:
            key = _read_key_from_stdin(stdin)
        except (EOFError, KeyboardInterrupt):
            print("No Jina key provided on stdin.\n" + _USAGE, file=sys.stderr)
            return 2
        if not key:
            print("No Jina key provided on stdin.\n" + _USAGE, file=sys.stderr)
            return 2
        target = lambda candidate: candidate == key  # noqa: E731
        reject_ambiguous = False
    elif (ref := _parse_ref_arg(args, "--fingerprint")) is not None:
        if not _FINGERPRINT_RE.fullmatch(ref):
            print(
                "Invalid --fingerprint value; expected sha256:<8 hex chars>. "
                "Do not pass a plaintext key in argv.\n" + _USAGE,
                file=sys.stderr,
            )
            return 2
        target = lambda candidate: key_fingerprint(candidate) == ref  # noqa: E731
        reject_ambiguous = True
    elif (ref := _parse_ref_arg(args, "--key-id")) is not None:
        if not _KEY_ID_RE.fullmatch(ref):
            print(
                "Invalid --key-id value; expected jina:<16 hex chars>. "
                "Do not pass a plaintext key in argv.\n" + _USAGE,
                file=sys.stderr,
            )
            return 2
        target = lambda candidate: key_id_for("jina", candidate) == ref  # noqa: E731
        reject_ambiguous = False
    else:
        print(_MIGRATION_HINT, file=sys.stderr)
        return 2

    try:
        marked = _mark_config_exhausted_by_matcher(
            target,
            reject_ambiguous=reject_ambiguous,
        )
    except KeysError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if marked:
        print("Marked Jina key as exhausted.")
        return 0

    print("Jina key was not found or ~/.multi-search/keys.json could not be updated.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
