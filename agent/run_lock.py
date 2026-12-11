"""
A lock that keeps two poll runs from overlapping, such as a cron pass that starts while the
previous one is still auditing, or `poll --once` next to a running `poll`.

It is an OS file lock on `DATA_DIR/poll.lock`, so it is released when the process exits, however
it exits; a stale lock file left behind holds nothing.
"""

import os
from pathlib import Path
from typing import IO

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt


class RunLock:
    """An exclusive, non-blocking lock on the file at `path`."""

    def __init__(self, path: Path):
        self.path = path
        self._handle: IO[str] | None = None

    def acquire(self) -> bool:
        """Take the lock; False when another process holds it."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+")
        try:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            handle.close()
            return False

        # The holder's process id, for an operator wondering who holds it.
        handle.seek(0)
        handle.truncate()
        handle.write(f"{os.getpid()}\n")
        handle.flush()
        self._handle = handle

        return True

    def release(self) -> None:
        """Release the lock if this process holds it."""
        if self._handle is not None:
            self._handle.close()
            self._handle = None
