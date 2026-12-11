"""
What the poller remembers about each contest across restarts, in `DATA_DIR/contests.json`.

A live contest is listed on every poll for its whole window, so the poller records each one it
tries: `handled` (submitted, or nothing to submit) and `failed` (trying again cannot help, or
it failed unexpectedly `MAX_ATTEMPTS` times) are never tried again; `retry` is tried again at
the next poll, until the contest leaves the listing at its deadline.

The findings a run shaped are kept in `DATA_DIR/findings/<task_id>.json`, so a retry submits
them without auditing again, and they stay there as a record of what was sent. A contest's
first attempt drops any left from before, so it audits afresh.

To try a contest again, delete its entry from `contests.json` while the agent is stopped: the
next poll audits it afresh, as a new contest.
"""

import os
import re
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from agent.types import Competition, SubmittedFinding

# Unexpected failures (a bug, a bad zip, the disk, a crash) a contest may have before it counts
# as failed. A failure that clears by itself or by the operator's action does not count.
MAX_ATTEMPTS = 3

_FINDINGS = TypeAdapter(list[SubmittedFinding])
_UNSAFE_FILE_NAME_CHARACTERS = re.compile(r"[^A-Za-z0-9_.-]")


class StateFileError(Exception):
    """The state file exists but cannot be read; the agent stops rather than start afresh."""


class ContestStatus(str, Enum):
    """Where the agent stands with a contest."""

    HANDLED = "handled"
    FAILED = "failed"
    RETRY = "retry"


class ContestRecord(BaseModel):
    """The agent's record of one contest."""

    task_id: str
    name: str | None = None
    status: ContestStatus
    # The attempts counted toward `MAX_ATTEMPTS`.
    attempts: int = 0
    # The outcome, or the last error.
    detail: str = ""
    updated_at: str = ""


class _StateFile(BaseModel):
    contests: dict[str, ContestRecord] = Field(default_factory=dict)


class ContestStore:
    """The contest records under `data_dir`, saved on every change."""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.path = data_dir / "contests.json"
        self._findings_dir = data_dir / "findings"
        self._state = self._load()

    def get(self, task_id: str) -> ContestRecord | None:
        """The record of `task_id`, or None when the agent never tried it."""
        return self._state.contests.get(task_id)

    def is_settled(self, task_id: str) -> bool:
        """Whether `task_id` is handled or failed, so never tried again."""
        record = self.get(task_id)

        return record is not None and record.status != ContestStatus.RETRY

    def start_attempt(self, competition: Competition) -> ContestRecord:
        """
        Record a new attempt at `competition` before it runs, as `retry`. It counts from the
        start, so an attempt that a crash cuts short counts; `mark_retry` takes it back.

        A first attempt drops the findings kept from an earlier run of the contest (its entry
        was deleted to try it again), so it audits afresh.
        """
        record = self.get(competition.task_id)
        attempts = record.attempts if record else 0
        if record is None:
            self._findings_path(competition.task_id).unlink(missing_ok=True)

        return self._put(
            ContestRecord(
                task_id=competition.task_id,
                name=competition.name,
                status=ContestStatus.RETRY,
                attempts=attempts + 1,
                detail="attempt in progress",
            )
        )

    def mark_handled(self, task_id: str, detail: str) -> ContestRecord:
        """Record that `task_id` is done: its findings were submitted, or there were none."""
        return self._update(task_id, ContestStatus.HANDLED, detail)

    def mark_failed(self, task_id: str, detail: str) -> ContestRecord:
        """Record that `task_id` failed for good."""
        return self._update(task_id, ContestStatus.FAILED, detail)

    def mark_retry(self, task_id: str, detail: str) -> ContestRecord:
        """
        Record that the attempt at `task_id` failed in a way that clears by itself or by the
        operator's action: `retry`, and the attempt does not count.
        """
        record = self.get(task_id) or ContestRecord(task_id=task_id, status=ContestStatus.RETRY)
        attempts = max(0, record.attempts - 1)

        return self._put(
            record.model_copy(
                update={"status": ContestStatus.RETRY, "attempts": attempts, "detail": detail}
            )
        )

    def mark_failed_attempt(self, task_id: str, detail: str) -> ContestRecord:
        """
        Record that the attempt at `task_id` failed unexpectedly: the attempt counts, and the
        contest is `retry`, or `failed` once `MAX_ATTEMPTS` attempts have counted.
        """
        record = self.get(task_id)
        attempts = record.attempts if record else 0
        status = ContestStatus.FAILED if attempts >= MAX_ATTEMPTS else ContestStatus.RETRY

        return self._update(task_id, status, detail)

    def load_findings(self, task_id: str) -> list[SubmittedFinding] | None:
        """The findings a run shaped for `task_id`, or None when there are none or they are
        unreadable, in which case the task is audited again."""
        path = self._findings_path(task_id)
        try:
            return _FINDINGS.validate_json(path.read_bytes())
        except (OSError, ValidationError):
            return None

    def save_findings(self, task_id: str, findings: list[SubmittedFinding]) -> None:
        """Keep the findings shaped for `task_id`."""
        _write_atomically(self._findings_path(task_id), _FINDINGS.dump_json(findings, indent=2))

    def _findings_path(self, task_id: str) -> Path:
        return self._findings_dir / f"{_UNSAFE_FILE_NAME_CHARACTERS.sub('_', task_id)}.json"

    def _update(self, task_id: str, status: ContestStatus, detail: str) -> ContestRecord:
        record = self.get(task_id) or ContestRecord(task_id=task_id, status=status)

        return self._put(record.model_copy(update={"status": status, "detail": detail}))

    def _put(self, record: ContestRecord) -> ContestRecord:
        record = record.model_copy(update={"updated_at": _now()})
        self._state.contests[record.task_id] = record
        _write_atomically(self.path, self._state.model_dump_json(indent=2).encode())

        return record

    def _load(self) -> _StateFile:
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return _StateFile()
        except OSError as e:
            raise StateFileError(f"Cannot read {self.path}: {e}") from e

        try:
            return _StateFile.model_validate_json(raw)
        except ValidationError as e:
            raise StateFileError(
                f"{self.path} is not a state file the agent can read. Fix it, or move it away to "
                "start afresh: every live contest is then audited again from scratch and, when it "
                f"has findings, submitted again: {e}"
            ) from e


def _write_atomically(path: Path, content: bytes) -> None:
    """Write `content` to `path` through a temporary file, so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("wb") as file:
        file.write(content)
        file.flush()
        # On disk before the rename, so a power loss leaves the old file or the new one, never
        # an empty one.
        os.fsync(file.fileno())
    os.replace(temporary, path)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
