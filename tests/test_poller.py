"""Which contests the poller runs, how it reads a failure, and how it waits between polls."""

import argparse
import logging
import zipfile

import pytest

from agent.arena_client import ArenaRequestError, InvalidApiKeyError, WrongApiUrlError
from agent.config import Settings
from agent.main import EXIT_CONFIG, _run
from agent.poller import FailureKind, classify_failure, supports
from agent.services.auditor import AuditError
from agent.task_run import DeadlinePassedError, TaskRunError
from tests.fake_platform import (
    AGENT_KEY,
    TERMS_DETAIL,
    FakeAuditor,
    FakePlatform,
    make_poller,
    no_answer,
    refusal,
)

SOLIDITY_ONLY = frozenset({"solidity"})


class _Stop(Exception):
    """Ends `run_forever` from the test's sleep."""


@pytest.mark.parametrize(
    ("profiles", "expected"),
    [
        (["solidity"], True),
        ([], True),
        (["Solidity"], True),
        (["vyper"], False),
        (["solidity", "vyper"], False),
    ],
)
def test_supports(profiles, expected):
    assert supports(profiles, SOLIDITY_ONLY) is expected


def test_an_agent_supporting_nothing_takes_only_contests_without_profiles():
    assert supports([], frozenset())
    assert not supports(["solidity"], frozenset())


def _ids(error: Exception) -> str:
    return f"{type(error).__name__}-{getattr(error, 'status_code', '')}"


@pytest.mark.parametrize(
    "error",
    [
        ArenaRequestError("Submitting", None, "Connection refused"),
        ArenaRequestError("Submitting", 429, "Rate limit exceeded: 10 per 10 minute"),
        ArenaRequestError("Submitting", 503, "Service unavailable"),
        ArenaRequestError("Submitting", 403, TERMS_DETAIL),
        InvalidApiKeyError("Submitting", 401, "Invalid API key"),
        AuditError("OpenAI request failed: rate limit", transient=True),
    ],
    ids=_ids,
)
def test_a_failure_that_clears_without_a_change_is_transient(error):
    assert classify_failure(error) is FailureKind.TRANSIENT


@pytest.mark.parametrize(
    "error",
    [
        ArenaRequestError("Reading the task details", 200, "the answer is not JSON"),
        AuditError("OpenAI request failed: model not found"),
        AuditError("Failed to parse JSON response"),
        zipfile.BadZipFile("truncated"),
        OSError("No space left on device"),
        RuntimeError("a bug"),
    ],
    ids=_ids,
)
def test_any_other_failure_is_unexpected(error):
    assert classify_failure(error) is FailureKind.UNEXPECTED


@pytest.mark.parametrize(
    "error",
    [
        ArenaRequestError("Submitting", 422, "Findings may only name source files ..."),
        ArenaRequestError("Submitting", 400, "Submission contains too many findings."),
        ArenaRequestError("Reading the task details", 403, "Task is not active anymore"),
        ArenaRequestError("Reading the task details", 404, "Task not found"),
        TaskRunError("the task has no files in scope"),
        DeadlinePassedError("the deadline has passed"),
    ],
    ids=_ids,
)
def test_a_failure_that_would_repeat_is_permanent(error):
    assert classify_failure(error) is FailureKind.PERMANENT


def test_run_forever_backs_off_and_then_waits_as_the_platform_asks(tmp_path):
    platform = FakePlatform()
    platform.queue("listing", no_answer(), refusal(503, "Service unavailable"))
    platform.queue("listing", refusal(429, "Rate limit exceeded: 10 per 10 minute"))
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 4:
            raise _Stop

    poller = make_poller(platform, FakeAuditor(), tmp_path, sleep=sleep)
    with pytest.raises(_Stop):
        poller.run_forever()

    # A minute, then two, after failures; a minute after a first 429; then Retry-After (120 s),
    # each plus the 5 s margin.
    assert sleeps == [65, 125, 65, 125]


def test_a_contest_left_to_retry_is_polled_again_within_five_minutes(tmp_path):
    """
    `Retry-After` is the time to the contest's deadline, here an hour: waiting it out would leave
    a contest that failed in its last hour untried.
    """
    platform = FakePlatform()
    platform.queue("listing", platform.listing("3600"), platform.listing("3600"))
    platform.queue("submission", refusal(503, "Service unavailable"))
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise _Stop

    poller = make_poller(platform, FakeAuditor(), tmp_path, sleep=sleep)
    with pytest.raises(_Stop):
        poller.run_forever()

    # Five minutes after the failed submission; once it is submitted, the hour the platform asks.
    assert sleeps == [305, 3605]
    assert len(platform.submissions) == 2


@pytest.mark.parametrize("status_code", [302, 404, 405])
def test_a_wrong_api_url_stops_both_poll_modes_at_once(tmp_path, status_code):
    platform = FakePlatform()
    platform.queue("listing", *[refusal(status_code, "Not here")] * 2)

    def sleep(seconds: float) -> None:
        # Any wait means the poller went on polling.
        raise _Stop

    poller = make_poller(platform, FakeAuditor(), tmp_path, sleep=sleep)

    with pytest.raises(WrongApiUrlError):
        poller.run_once()
    with pytest.raises(WrongApiUrlError):
        poller.run_forever()


@pytest.mark.parametrize(
    "error",
    [
        WrongApiUrlError("Listing the live contests", 404, "Not Found"),
        InvalidApiKeyError("Listing the live contests", 401, "Invalid API key"),
    ],
    ids=["wrong-url", "refused-key"],
)
def test_a_setup_error_exits_with_the_config_code(tmp_path, monkeypatch, caplog, error):
    def refused(*args, **kwargs):
        raise error

    monkeypatch.setattr("agent.main.run_poll", refused)
    config = Settings(
        _env_file=None,
        openai_api_key="unused",
        agentarena_api_url="https://backend.test",
        agentarena_api_key=AGENT_KEY,
        data_dir=str(tmp_path),
    )

    with caplog.at_level(logging.ERROR):
        exit_code = _run(argparse.Namespace(mode="poll", once=True), config)

    assert exit_code == EXIT_CONFIG
    assert any(error.ADVICE in record.getMessage() for record in caplog.records)
