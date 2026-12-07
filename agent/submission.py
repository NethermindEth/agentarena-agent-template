"""
Shaping the auditor's findings into a submission the platform accepts.

The platform refuses a submission whole for one bad value: a severity other than exactly
`High`, `Medium`, `Low` or `Info` (422), more than 20 findings (400), more than 50 files in a
finding or a path over 1024 characters (422), or a file that is not a source file of the task's
language profiles (422). So each finding's severity is normalised, each path is cleaned and kept
only when the platform would accept it, and the most severe findings are kept when there are too
many. A finding left with no file is still sent: the platform accepts `file_paths: []`.
"""

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from agent.language_profiles import is_source_file
from agent.services.auditor import VulnerabilityFinding
from agent.types import LanguageProfile, Severity, SubmittedFinding, TaskResponse

logger = logging.getLogger(__name__)

# Most severe first; a finding's rank is its index here.
SEVERITIES: tuple[Severity, ...] = ("High", "Medium", "Low", "Info")

MAX_FINDINGS_PER_SUBMISSION = 20
MAX_FILES_PER_FINDING = 50
MAX_PATH_LENGTH = 1024

# What models write instead of the four severities, lower-cased.
_SEVERITY_ALIASES: dict[str, Severity] = {
    "critical": "High",
    "high": "High",
    "medium": "Medium",
    "moderate": "Medium",
    "low": "Low",
    "info": "Info",
    "informational": "Info",
    "information": "Info",
    "note": "Info",
    "gas": "Info",
    "optimization": "Info",
    "optimisation": "Info",
}

# A line reference after the file: `:21`, `:21-30`, `:21:5`, or GitHub's `#L21-L30`.
_LINE_SUFFIX = re.compile(r"(?::\d+(?:[-:]\d+)*|#L\d+(?:-L?\d+)?)$")


@dataclass
class ShapedSubmission:
    """The findings to submit and what shaping changed, one line per change for the log."""

    findings: list[SubmittedFinding]
    notes: list[str] = field(default_factory=list)
    severity_changes: int = 0
    dropped_paths: int = 0
    dropped_findings: int = 0


@dataclass(frozen=True)
class FileRule:
    """
    Which files the platform accepts in a task's findings: the source files of its language
    profiles that the profile does not exclude. A task saved before language profiles existed has
    none; the platform then accepts whatever an admin-defined profile matches, which the agent
    cannot see, so the agent keeps to the task's scope (`selectedFiles`), or to every path when
    that is empty.
    """

    has_profiles: bool
    profiles: tuple[LanguageProfile, ...]
    scope: frozenset[str]

    @classmethod
    def for_task(cls, task: TaskResponse) -> "FileRule":
        """The rule for `task`, from its details."""
        # Decided by `selectedProfiles`, as the platform does: a task naming profiles that did not
        # resolve to any accepts no file at all.
        return cls(
            has_profiles=bool(task.selectedProfiles),
            profiles=tuple(task.languageProfiles),
            scope=frozenset(task.selectedFiles or []),
        )

    def accepts(self, path: str) -> bool:
        """Whether the platform would accept `path`, already normalised, in a finding."""
        if self.has_profiles:
            return is_source_file(path, self.profiles)

        return not self.scope or path in self.scope


def normalise_severity(raw: str) -> Severity:
    """
    `raw` as one of the platform's four severities: `Critical` becomes `High`, `Informational`
    becomes `Info`, case is ignored, and anything unknown becomes `Info`, with a warning.
    """
    severity = _SEVERITY_ALIASES.get(raw.strip().lower())
    if severity is None:
        # Info may undersell the finding: a model's own scale is worth adding to the aliases.
        logger.warning(f"Unknown severity {raw!r} sent as Info")
        return "Info"

    return severity


def normalise_path(raw: str) -> str | None:
    """
    `raw` as a repo-relative POSIX path without a line reference, or None when nothing usable is
    left (empty, or climbing out with `..`).
    """
    path = raw.strip().strip("`'\"").replace("\\", "/")
    path = _LINE_SUFFIX.sub("", path)
    parts = [part for part in PurePosixPath(path).parts if part not in ("/", ".")]
    if not parts or ".." in parts:
        return None

    return "/".join(parts)


def shape_findings(findings: Sequence[VulnerabilityFinding], rule: FileRule) -> ShapedSubmission:
    """`findings` as the platform accepts them for a task whose files `rule` describes."""
    shaped = ShapedSubmission(findings=[])
    for finding in findings:
        shaped.findings.append(_shaped_finding(finding, rule, shaped))

    if len(shaped.findings) > MAX_FINDINGS_PER_SUBMISSION:
        shaped.dropped_findings = len(shaped.findings) - MAX_FINDINGS_PER_SUBMISSION
        shaped.findings = most_severe(shaped.findings, MAX_FINDINGS_PER_SUBMISSION)
        shaped.notes.append(
            f"Kept the {MAX_FINDINGS_PER_SUBMISSION} most severe findings, dropped "
            f"{shaped.dropped_findings}: the platform takes at most "
            f"{MAX_FINDINGS_PER_SUBMISSION} per submission"
        )

    return shaped


def most_severe(findings: list[SubmittedFinding], limit: int) -> list[SubmittedFinding]:
    """The `limit` most severe of `findings`, earlier first among equals, in their order."""
    ranked = sorted(
        range(len(findings)), key=lambda index: (SEVERITIES.index(findings[index].severity), index)
    )

    return [findings[index] for index in sorted(ranked[:limit])]


def _shaped_finding(
    finding: VulnerabilityFinding, rule: FileRule, shaped: ShapedSubmission
) -> SubmittedFinding:
    """One finding with its severity normalised and its paths filtered; changes go on `shaped`."""
    severity = normalise_severity(finding.severity)
    if severity != finding.severity:
        shaped.severity_changes += 1
        shaped.notes.append(f"'{finding.title}': severity {finding.severity!r} sent as {severity}")

    file_paths: list[str] = []
    for raw_path in finding.file_paths:
        path = normalise_path(raw_path)
        reason = "not a repo-relative path" if path is None else _refusal(path, rule, file_paths)
        if path is not None and reason is None:
            file_paths.append(path)
            continue

        shaped.dropped_paths += 1
        shaped.notes.append(f"'{finding.title}': dropped file {raw_path!r}, {reason}")

    return SubmittedFinding(
        title=finding.title,
        description=finding.description,
        severity=severity,
        file_paths=file_paths,
    )


def _refusal(path: str, rule: FileRule, kept: list[str]) -> str | None:
    """Why `path` cannot join the `kept` paths of its finding, or None when it can."""
    if path in kept:
        return "named twice"
    if len(path) > MAX_PATH_LENGTH:
        return f"longer than {MAX_PATH_LENGTH} characters"
    if not rule.accepts(path):
        return "not a source file of the task's language profiles"
    if len(kept) >= MAX_FILES_PER_FINDING:
        return f"over the {MAX_FILES_PER_FINDING} files a finding may name"

    return None
