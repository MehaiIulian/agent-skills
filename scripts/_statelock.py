#!/usr/bin/env python3
"""Cross-process exclusive lock and atomic writes for `.aidlc/state.json`.

Parallel writers (several subagents running `state.py` at once) serialize on an
advisory OS lock held on `.aidlc/.state.lock` for the full read-modify-write
cycle, so no update is lost. Every JSON write goes through a temp file followed
by `os.replace`, so readers never observe a half-written file.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import stat
import tempfile
import time
from pathlib import Path
from typing import Any, Iterator

LOCK_FILENAME = ".state.lock"
DEFAULT_TIMEOUT_SECONDS = 30.0
_POLL_INTERVAL_SECONDS = 0.05

if os.name == "nt":  # pragma: no cover - exercised on Windows only
    import msvcrt

    def _try_lock(fd: int) -> bool:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                return False
            raise

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


class StateLockTimeout(RuntimeError):
    """Raised when the state lock cannot be acquired within the timeout."""


# Re-entrancy: nested acquisitions of the same lock path in one process are no-ops.
_HELD: dict[str, int] = {}


@contextlib.contextmanager
def state_lock(aidlc_dir: Path, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> Iterator[None]:
    """Hold an exclusive, re-entrant, cross-process lock on `<aidlc_dir>/.state.lock`."""
    aidlc_dir.mkdir(parents=True, exist_ok=True)
    lock_path = str((aidlc_dir / LOCK_FILENAME).resolve())
    if lock_path in _HELD:
        _HELD[lock_path] += 1
        try:
            yield
        finally:
            _HELD[lock_path] -= 1
        return

    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        deadline = time.monotonic() + max(0.0, timeout)
        while not _try_lock(fd):
            if time.monotonic() >= deadline:
                raise StateLockTimeout(
                    f"Timed out after {timeout:.1f}s waiting for {lock_path}; "
                    "another AI-DLC writer is still running. Retry, or raise "
                    "orchestration.state_lock_timeout_seconds."
                )
            time.sleep(_POLL_INTERVAL_SECONDS)
        try:
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        except OSError:
            pass
        _HELD[lock_path] = 1
        try:
            yield
        finally:
            _HELD.pop(lock_path, None)
            _unlock(fd)
    finally:
        os.close(fd)


def _target_file_mode(path: Path) -> int:
    try:
        return stat.S_IMODE(os.stat(path).st_mode)
    except OSError:
        if os.name == "nt":
            return 0o644
        umask = os.umask(0o022)
        os.umask(umask)
        return 0o666 & ~umask


def atomic_write_text(path: Path, text: str) -> None:
    """Write `text` to `path` atomically (temp file in same dir + fsync + mode + os.replace)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = _target_file_mode(path)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
            if hasattr(os, "fchmod"):
                os.fchmod(fh.fileno(), mode)
        if not hasattr(os, "fchmod"):
            with contextlib.suppress(OSError):
                os.chmod(tmp, mode)
        Path(tmp).replace(path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def atomic_write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, indent=2) + "\n")
