"""Writer protocol shared with desktop keys_file.rs.

Lock the stable parent directory (Unix flock), never the inode replaced by
rename. Windows uses exclusive creation with kernel delete-on-close in that
same directory. Neither protocol requires stale-lock guessing or unlinking a
live lock. Serializing sibling credentials costs a little concurrency but keeps
aliases of the directory coordinated and leaves no permanent lock files.
Hold one lock only, from the fresh read through replacement, never over I/O
with a provider. Readers see complete files via atomic replacement.
"""
import errno
import os
import time
from contextlib import contextmanager
from pathlib import Path

if os.name != "nt":
    import fcntl


def _try_lock(parent: Path) -> int | None:
    if os.name == "nt":
        try:
            return os.open(parent / ".credentials.lock", os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_TEMPORARY)
        except (FileExistsError, PermissionError):  # Includes delete pending.
            return None
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException as exc:
        os.close(fd)
        if isinstance(exc, OSError) and exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
            return None
        raise
    return fd


@contextmanager
def credential_lock(path: Path, error: type[ValueError]):
    deadline = time.monotonic() + 5
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        while (fd := _try_lock(path.parent)) is None:
            if time.monotonic() >= deadline:
                raise error("credential file is busy; retry later")
            time.sleep(0.02)
    except OSError:
        raise error("cannot lock credential file") from None
    try:
        yield
    finally:
        os.close(fd)
