"""Statically disable a Jina key by setting ``exhausted: true`` in the config.

Live key health (cooldown / quota / invalid) is owned by the SQLite key-state
store; this CLI only flips the operator-controlled static opt-out flag in
``~/.multi-search/keys.json`` so a known-dead key never enters rotation.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .credential_lock import credential_lock
from .keys import KeysError, default_keys_file, write_keys_file_atomic


def _mark_config_exhausted(key_to_mark: str) -> bool:
    keys_file = default_keys_file()
    with credential_lock(keys_file, KeysError):
        return _mark_locked(keys_file, key_to_mark)


def _mark_locked(keys_file: Path, key_to_mark: str) -> bool:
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

    changed = False

    def _mark(val):
        nonlocal changed
        if isinstance(val, str):
            if val == key_to_mark:
                changed = True
                return {"key": val, "exhausted": True}
            return val
        if isinstance(val, dict):
            if val.get("key") == key_to_mark and not val.get("exhausted"):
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


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1 or not args[0].strip():
        print("Usage: python -m multi_search_mcp.src.state.mark_exhausted <jina-key>", file=sys.stderr)
        return 2

    try:
        marked = _mark_config_exhausted(args[0].strip())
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
