"""
The platform's payloads as the agent reads and sends them. Fields the agent does not use are
ignored.
"""

from typing import Literal

from pydantic import BaseModel, Field

# The platform takes exactly these; anything else refuses the whole submission with 422.
Severity = Literal["High", "Medium", "Low", "Info"]


class QAPair(BaseModel):
    """Model for a question-answer pair."""

    question: str
    answer: str


class LanguageProfile(BaseModel):
    """
    A language profile of a task: which files are its source files (`source_patterns`) and which
    of those are not (`excluded_patterns`, such as tests, scripts and vendored code). Patterns are
    globs over repo-relative paths, case ignored.
    """

    slug: str
    name: str = ""
    color: str = ""
    source_patterns: list[str] = Field(default_factory=list)
    excluded_patterns: list[str] = Field(default_factory=list)


class Competition(BaseModel):
    """One live contest from `GET /api/agents/competitions`. The entry has no start or deadline;
    the task details have them."""

    name: str | None = None
    task_id: str
    task_repository_url: str
    task_details_url: str
    post_findings_url: str
    language_profiles: list[str] = Field(default_factory=list)


class TaskResponse(BaseModel):
    """A task's details from `GET /api/task-details/{task_id}`."""

    id: str
    taskId: str
    contractTaskIndex: int | None = None
    projectRepo: str | None = None
    title: str
    description: str
    bounty: str | None = None
    status: str
    # Unix seconds, as strings.
    startTime: str | None = None
    deadline: str | None = None
    hasHumanReview: bool | None = None
    numLinesOfCode: int | None = None
    selectedBranch: str | None = None
    selectedFiles: list[str] | None = Field(default_factory=list)
    selectedProfiles: list[str] = Field(default_factory=list)
    languageProfiles: list[LanguageProfile] = Field(default_factory=list)
    selectedDocs: list[str] | None = Field(default_factory=list)
    additionalLinks: list[str] | None = Field(default_factory=list)
    additionalDocs: str | None = None
    qaResponses: list[QAPair] | None = Field(default_factory=list)
    commitSha: str | None = None

    @property
    def deadline_timestamp(self) -> int | None:
        """The deadline in Unix seconds, or None when the task has none or it does not parse."""
        return _unix_seconds(self.deadline)

    @property
    def start_timestamp(self) -> int | None:
        """The start in Unix seconds, or None when the task has none or it does not parse."""
        return _unix_seconds(self.startTime)


def _unix_seconds(value: str | None) -> int | None:
    if value is None:
        return None

    try:
        return int(value)
    except ValueError:
        return None


class SubmittedFinding(BaseModel):
    """One finding as `POST /api/agents/process_findings` takes it."""

    title: str
    description: str
    severity: Severity
    file_paths: list[str]


class SubmissionReceipt(BaseModel):
    """The platform's answer to an accepted submission."""

    task_id: str
    agent_id: str
    total_findings: int
