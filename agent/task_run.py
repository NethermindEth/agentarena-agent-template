"""
One task run, shared by `poll` and `selftest`: read the task's details, download and unpack its
repository, audit the files in scope, shape the findings and submit them before the deadline.

Each step reports one line when it succeeds; a failure raises. A `TaskRunError` cannot succeed by
trying again; any other error may.

When the platform refuses the findings' file paths (422), which happens when it and the agent
disagree on the task's source files, the findings are sent once more without any: an empty
`file_paths` always passes that check.
"""

import logging
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from agent.arena_client import ArenaClient, ArenaRequestError
from agent.repository import read_files, unpack_repository
from agent.services.auditor import SolidityAuditor
from agent.submission import FileRule, shape_findings
from agent.types import Competition, SubmissionReceipt, SubmittedFinding, TaskResponse

logger = logging.getLogger(__name__)

# The steps in their order, each named as a `StepReporter` receives it.
STEPS = ("details", "repository", "audit", "submission")

# Seconds before the deadline after which nothing is sent: the platform takes a submission up to
# and including the deadline second, by its own clock, and the request needs time to get there.
DEADLINE_MARGIN_SECONDS = 15

# How the platform's 422 for a file outside the task's language profiles starts (backend
# services/finding_files.py); any other 422 is a value the agent sent wrong.
REFUSED_FILES_DETAIL_PREFIX = "Findings may only name"

StepReporter = Callable[[str, str], None]


class TaskRunError(Exception):
    """A run that trying again cannot fix, such as a task without files in scope."""


class DeadlinePassedError(TaskRunError):
    """The deadline is too close or past: the platform would refuse the submission."""


class FindingsCache(Protocol):
    """Where a run keeps the findings it shaped, so a retry submits them without a new audit."""

    def load_findings(self, task_id: str) -> list[SubmittedFinding] | None: ...

    def save_findings(self, task_id: str, findings: list[SubmittedFinding]) -> None: ...


@dataclass(frozen=True)
class TaskRunResult:
    """
    The task, the findings the run settled on, and the platform's receipt when it sent them.
    `without_file_paths` when they were accepted only once their file paths were emptied.
    """

    task: TaskResponse
    findings: list[SubmittedFinding]
    receipt: SubmissionReceipt | None
    without_file_paths: bool = False


def run_task(
    client: ArenaClient,
    auditor: SolidityAuditor,
    links: Competition,
    report: StepReporter,
    *,
    check_deadline: bool = True,
    submit_empty: bool = False,
    cache: FindingsCache | None = None,
    clock: Callable[[], float] = time.time,
) -> TaskRunResult:
    """
    Run the task `links` points at, from its details to its submission.

    `check_deadline` refuses to start or submit past the deadline (off for TESTTASK, which takes
    findings at any time). With no findings nothing is sent unless `submit_empty`: an empty
    submission withdraws the agent's earlier one for the task. `cache` gives the findings of an
    earlier attempt when it holds them, so they are submitted without a new audit.

    Raises:
        TaskRunError: the run cannot succeed, so trying again is pointless.
        InvalidApiKeyError: the platform refused the key.
        ArenaRequestError, AuditError: a step failed, possibly for now only.
    """
    task = client.task_details(links.task_details_url)
    report("details", _describe_task(task))
    if check_deadline:
        _ensure_before_deadline(task, clock())

    findings = cache.load_findings(task.taskId) if cache else None
    if findings is not None:
        report("repository", "skipped, the findings of an earlier attempt are kept")
        report("audit", f"skipped, {len(findings)} findings kept from an earlier attempt")
    else:
        findings = _audit(client, auditor, links, task, report)
        if cache:
            cache.save_findings(task.taskId, findings)

    if not findings and not submit_empty:
        report("submission", "nothing sent, no findings (an empty submission would withdraw)")
        return TaskRunResult(task=task, findings=findings, receipt=None)

    if check_deadline:
        _ensure_before_deadline(task, clock())
    try:
        receipt = client.submit_findings(links.post_findings_url, task.taskId, findings)
    except ArenaRequestError as error:
        if not is_refused_files(error):
            raise
        logger.warning(
            f"{task.taskId}: the platform refused the findings' file paths, so they are sent "
            f"again without any: {error.detail}"
        )
    else:
        report("submission", f"accepted, the platform stored {receipt.total_findings} findings")
        return TaskRunResult(task=task, findings=findings, receipt=receipt)

    # Kept before sending, so a retry after a transient failure resends these, not the refused
    # paths.
    findings = [finding.model_copy(update={"file_paths": []}) for finding in findings]
    if cache:
        cache.save_findings(task.taskId, findings)
    if check_deadline:
        _ensure_before_deadline(task, clock())
    receipt = client.submit_findings(links.post_findings_url, task.taskId, findings)
    report(
        "submission",
        f"accepted without file paths, the platform stored {receipt.total_findings} findings",
    )

    return TaskRunResult(task=task, findings=findings, receipt=receipt, without_file_paths=True)


def is_refused_files(error: ArenaRequestError) -> bool:
    """Whether `error` is the platform refusing a file a finding names as not the task's code."""
    return error.status_code == 422 and error.detail.startswith(REFUSED_FILES_DETAIL_PREFIX)


def _audit(
    client: ArenaClient,
    auditor: SolidityAuditor,
    links: Competition,
    task: TaskResponse,
    report: StepReporter,
) -> list[SubmittedFinding]:
    """Download and unpack the repository, audit the scope, and shape what the model found."""
    scope = task.selectedFiles or []
    if not scope:
        raise TaskRunError("the task has no files in scope (selectedFiles is empty)")

    # Removed with everything in it when the run ends, however it ends.
    with tempfile.TemporaryDirectory(prefix=f"audit-{task.taskId}-") as work_dir:
        archive = Path(work_dir) / "repository.zip"
        size = client.download_repository(links.task_repository_url, archive)
        repo_root = unpack_repository(archive, Path(work_dir) / "repository")
        contracts = read_files(repo_root, scope)
        if contracts.files_read == 0:
            raise TaskRunError("none of the files in scope is in the repository")

        docs = read_files(repo_root, task.selectedDocs or [], text_only=True)
        found = f"{contracts.files_read} of {len(scope)} files in scope found"
        report("repository", f"{size / 1_000_000:.1f} MB, {found}")

        audit = auditor.audit(
            contracts.text,
            docs.text,
            task.additionalLinks,
            task.additionalDocs,
            task.qaResponses,
        )

    shaped = shape_findings(audit.findings, FileRule.for_task(task))
    for note in shaped.notes:
        logger.info(f"{task.taskId}: {note}")
    report(
        "audit",
        f"{len(audit.findings)} findings from the model, {len(shaped.findings)} to submit "
        f"({shaped.severity_changes} severities normalised, {shaped.dropped_paths} file paths "
        f"dropped, {shaped.dropped_findings} findings over the limit)",
    )

    return shaped.findings


def _describe_task(task: TaskResponse) -> str:
    """One line about `task` for the details step."""
    profiles = ", ".join(task.selectedProfiles) or "none"

    return (
        f"{task.title!r}, {len(task.selectedFiles or [])} files in scope, "
        f"language profiles: {profiles}, deadline: {_format_time(task.deadline_timestamp)}"
    )


def _ensure_before_deadline(task: TaskResponse, now: float) -> None:
    """Raise `DeadlinePassedError` when the task's deadline leaves no time to submit."""
    deadline = task.deadline_timestamp
    if deadline is not None and now > deadline - DEADLINE_MARGIN_SECONDS:
        raise DeadlinePassedError(
            f"the deadline, {_format_time(deadline)}, has passed or is under "
            f"{DEADLINE_MARGIN_SECONDS} s away"
        )


def _format_time(timestamp: int | None) -> str:
    """`timestamp` as a UTC date and time, or "none"."""
    if timestamp is None:
        return "none"

    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
