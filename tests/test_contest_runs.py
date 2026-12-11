"""
A contest's run through the poller against a fake platform: which failures use up an attempt,
the fallback for refused file paths, and when findings kept from an earlier attempt are reused.
"""

import logging

import httpx
import pytest

from agent.arena_client import InvalidApiKeyError
from agent.contest_state import MAX_ATTEMPTS, ContestStatus, ContestStore
from agent.services.auditor import Audit, AuditError
from agent.types import SubmittedFinding
from tests.fake_platform import (
    REFUSED_FILES_DETAIL,
    TASK_ID,
    TERMS_DETAIL,
    FakeAuditor,
    FakePlatform,
    finding,
    make_poller,
    no_answer,
    refusal,
)

# More runs than the attempts a contest has, to show a failure kind never uses them up.
RUNS = MAX_ATTEMPTS + 2


def _record(data_dir):
    record = ContestStore(data_dir).get(TASK_ID)
    assert record is not None

    return record


@pytest.mark.parametrize(
    ("route", "answer"),
    [
        ("details", no_answer()),
        ("details", refusal(429, "Rate limit exceeded: 30 per 1 minute")),
        ("repository", refusal(503, "Service unavailable")),
        ("submission", refusal(500, "Internal Server Error")),
        ("submission", refusal(403, TERMS_DETAIL)),
    ],
    ids=["no-answer", "429", "503", "500", "terms-403"],
)
def test_a_transient_platform_failure_never_uses_up_attempts(tmp_path, route, answer):
    platform = FakePlatform()
    platform.queue(route, *[answer] * RUNS)
    poller = make_poller(platform, FakeAuditor(), tmp_path)

    for _ in range(RUNS):
        poller.run_once()

    record = _record(tmp_path)
    assert record.status == ContestStatus.RETRY
    assert record.attempts == 0

    poller.run_once()

    assert _record(tmp_path).status == ContestStatus.HANDLED


def test_a_transient_model_failure_never_uses_up_attempts(tmp_path):
    rate_limited = AuditError("OpenAI request failed: rate limit", transient=True)
    platform = FakePlatform()
    poller = make_poller(platform, FakeAuditor(*[rate_limited] * RUNS, Audit()), tmp_path)

    for _ in range(RUNS):
        poller.run_once()

    record = _record(tmp_path)
    assert record.status == ContestStatus.RETRY
    assert record.attempts == 0


def test_the_terms_notice_is_logged_as_an_error_with_the_platform_detail(tmp_path, caplog):
    platform = FakePlatform()
    platform.queue("submission", refusal(403, TERMS_DETAIL))

    with caplog.at_level(logging.WARNING):
        make_poller(platform, FakeAuditor(), tmp_path).run_once()

    errors = [entry.getMessage() for entry in caplog.records if entry.levelno == logging.ERROR]
    assert any(TERMS_DETAIL in message for message in errors)


def test_a_refused_key_mid_run_stops_without_using_an_attempt(tmp_path):
    platform = FakePlatform()
    platform.queue("submission", *[refusal(401, "Invalid API key")] * RUNS)
    poller = make_poller(platform, FakeAuditor(), tmp_path)

    for _ in range(RUNS):
        with pytest.raises(InvalidApiKeyError):
            poller.run_once()

    record = _record(tmp_path)
    assert record.status == ContestStatus.RETRY
    assert record.attempts == 0


def test_stopping_the_agent_mid_run_does_not_use_an_attempt(tmp_path):
    poller = make_poller(FakePlatform(), FakeAuditor(KeyboardInterrupt()), tmp_path)

    with pytest.raises(KeyboardInterrupt):
        poller.run_once()

    record = _record(tmp_path)
    assert record.status == ContestStatus.RETRY
    assert record.attempts == 0


def _cut_short(data_dir, runs: int) -> None:
    """`runs` runs of the contest killed mid-audit: each attempt counts, and none has an outcome."""
    competition = FakePlatform().client().task_links(TASK_ID)
    for _ in range(runs):
        ContestStore(data_dir).start_attempt(competition)


def test_a_contest_cut_short_on_every_attempt_fails_without_another_run(tmp_path):
    _cut_short(tmp_path, MAX_ATTEMPTS)
    platform = FakePlatform()
    auditor = FakeAuditor()

    make_poller(platform, auditor, tmp_path).run_once()

    record = _record(tmp_path)
    assert record.status == ContestStatus.FAILED
    assert record.detail == f"cut short {MAX_ATTEMPTS} times"
    assert auditor.calls == 0
    assert platform.requests_to("details") == []


def test_a_contest_cut_short_with_attempts_left_runs_again(tmp_path):
    _cut_short(tmp_path, MAX_ATTEMPTS - 1)
    platform = FakePlatform()

    make_poller(platform, FakeAuditor(), tmp_path).run_once()

    record = _record(tmp_path)
    assert record.status == ContestStatus.HANDLED
    assert record.attempts == MAX_ATTEMPTS
    assert len(platform.submissions) == 1


@pytest.mark.parametrize(
    ("route", "answer", "auditor"),
    [
        ("details", httpx.Response(200, text="<html>"), FakeAuditor()),
        ("repository", httpx.Response(200, content=b"not a zip"), FakeAuditor()),
        (None, None, FakeAuditor(RuntimeError("a bug"))),
        (None, None, FakeAuditor(AuditError("Failed to parse JSON response"))),
    ],
    ids=["unreadable-success", "bad-zip", "bug", "model-answer-not-json"],
)
def test_an_unexpected_failure_uses_up_the_attempts(tmp_path, route, answer, auditor):
    platform = FakePlatform()
    if route is not None:
        platform.queue(route, *[answer] * RUNS)
    poller = make_poller(platform, auditor, tmp_path)

    statuses = []
    for _ in range(MAX_ATTEMPTS):
        poller.run_once()
        statuses.append(_record(tmp_path).status)

    assert statuses == [ContestStatus.RETRY] * (MAX_ATTEMPTS - 1) + [ContestStatus.FAILED]
    assert _record(tmp_path).attempts == MAX_ATTEMPTS

    requests_before = len(platform.requests)
    poller.run_once()

    assert len(platform.requests) == requests_before + 1, "only the listing, the contest is over"


@pytest.mark.parametrize(
    ("route", "answer"),
    [
        ("details", refusal(404, "Task not found")),
        ("details", refusal(403, "Task is not active anymore")),
        ("submission", refusal(400, "Submission contains too many findings.")),
        ("submission", refusal(422, [{"loc": ["body", "findings"], "msg": "bad severity"}])),
    ],
    ids=["404", "403-outside-window", "400", "422-other"],
)
def test_a_permanent_refusal_fails_the_contest_at_once(tmp_path, route, answer):
    platform = FakePlatform()
    platform.queue(route, answer)
    auditor = FakeAuditor()
    poller = make_poller(platform, auditor, tmp_path)

    poller.run_once()
    poller.run_once()

    record = _record(tmp_path)
    assert record.status == ContestStatus.FAILED
    assert record.attempts == 1
    assert len(platform.requests_to("details")) == 1
    assert len(platform.submissions) <= 1, "a refused submission is never sent again"


def test_a_passed_deadline_fails_the_contest_at_once(tmp_path):
    platform = FakePlatform(deadline=1)
    auditor = FakeAuditor()

    make_poller(platform, auditor, tmp_path).run_once()

    assert _record(tmp_path).status == ContestStatus.FAILED
    assert auditor.calls == 0
    assert platform.submissions == []


def test_refused_file_paths_are_sent_once_more_without_any(tmp_path, caplog):
    platform = FakePlatform()
    platform.queue("submission", refusal(422, REFUSED_FILES_DETAIL))

    with caplog.at_level(logging.WARNING):
        make_poller(platform, FakeAuditor(), tmp_path).run_once()

    first, second = platform.submissions
    assert first["findings"][0]["file_paths"] == ["src/Vault.sol"]
    assert [sent["file_paths"] for sent in second["findings"]] == [[]]

    record = _record(tmp_path)
    assert record.status == ContestStatus.HANDLED
    assert "without file paths" in record.detail

    warnings = [entry.getMessage() for entry in caplog.records if entry.levelno == logging.WARNING]
    assert any(REFUSED_FILES_DETAIL in message for message in warnings)
    kept = ContestStore(tmp_path).load_findings(TASK_ID)
    assert kept is not None
    assert kept[0].file_paths == []


def test_a_contest_refused_again_after_the_fallback_fails(tmp_path):
    platform = FakePlatform()
    platform.queue(
        "submission",
        refusal(422, REFUSED_FILES_DETAIL),
        refusal(422, REFUSED_FILES_DETAIL),
    )
    poller = make_poller(platform, FakeAuditor(), tmp_path)

    poller.run_once()
    poller.run_once()

    assert len(platform.submissions) == 2
    assert _record(tmp_path).status == ContestStatus.FAILED


def test_another_422_gets_no_fallback(tmp_path):
    platform = FakePlatform()
    platform.queue("submission", refusal(422, "Severity must be High, Medium, Low or Info"))

    make_poller(platform, FakeAuditor(), tmp_path).run_once()

    assert len(platform.submissions) == 1
    assert _record(tmp_path).status == ContestStatus.FAILED


def test_a_contest_without_a_record_is_audited_afresh(tmp_path):
    """Its entry was deleted to try it again: the findings kept from before are not reused."""
    stale = SubmittedFinding(title="Old", description="D", severity="Low", file_paths=[])
    ContestStore(tmp_path).save_findings(TASK_ID, [stale])
    platform = FakePlatform()
    auditor = FakeAuditor()

    make_poller(platform, auditor, tmp_path).run_once()

    assert auditor.calls == 1
    assert [sent["title"] for sent in platform.submissions[0]["findings"]] == ["Reentrancy"]
    kept = ContestStore(tmp_path).load_findings(TASK_ID)
    assert kept is not None
    assert [kept_finding.title for kept_finding in kept] == ["Reentrancy"]


def test_a_contest_to_retry_submits_the_findings_kept_from_its_last_attempt(tmp_path):
    platform = FakePlatform()
    platform.queue("submission", refusal(503, "Service unavailable"))
    auditor = FakeAuditor(Audit(findings=[finding("First")]), Audit(findings=[finding("Second")]))
    poller = make_poller(platform, auditor, tmp_path)

    poller.run_once()
    poller.run_once()

    assert auditor.calls == 1
    assert platform.submissions[1] == platform.submissions[0]
    assert _record(tmp_path).status == ContestStatus.HANDLED


def test_poll_mode_never_submits_an_empty_list(tmp_path):
    platform = FakePlatform()

    make_poller(platform, FakeAuditor(Audit(findings=[])), tmp_path).run_once()

    assert platform.submissions == []
    record = _record(tmp_path)
    assert record.status == ContestStatus.HANDLED
    assert record.detail == "nothing to submit"


def test_the_prompt_names_each_file_by_its_path(tmp_path):
    auditor = FakeAuditor()

    make_poller(FakePlatform(), auditor, tmp_path).run_once()

    assert auditor.contracts == ["// src/Vault.sol\ncontract Vault {}\n\n"]
