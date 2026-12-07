"""The contest state kept in DATA_DIR across restarts, and the lock against overlapping runs."""

import pytest

from agent import contest_state
from agent.contest_state import MAX_ATTEMPTS, ContestStatus, ContestStore, StateFileError
from agent.run_lock import RunLock
from agent.types import Competition, SubmittedFinding


def _competition(task_id: str = "T1") -> Competition:
    return Competition(
        name="Contest",
        task_id=task_id,
        task_repository_url=f"https://backend/api/task-repository/{task_id}",
        task_details_url=f"https://backend/api/task-details/{task_id}",
        post_findings_url="https://backend/api/agents/process_findings",
        language_profiles=["solidity"],
    )


def test_a_handled_contest_stays_handled_after_a_restart(tmp_path):
    store = ContestStore(tmp_path)
    store.start_attempt(_competition())
    store.mark_handled("T1", "submitted")

    restarted = ContestStore(tmp_path)

    record = restarted.get("T1")
    assert record is not None
    assert record.status == ContestStatus.HANDLED
    assert record.attempts == 1
    assert record.name == "Contest"
    assert restarted.is_settled("T1")


def test_an_unknown_contest_is_not_settled(tmp_path):
    store = ContestStore(tmp_path)

    assert store.get("T1") is None
    assert not store.is_settled("T1")


def test_an_attempt_cut_short_counts_and_stays_to_retry(tmp_path):
    ContestStore(tmp_path).start_attempt(_competition())

    record = ContestStore(tmp_path).get("T1")

    assert record is not None
    assert record.status == ContestStatus.RETRY
    assert record.attempts == 1


def test_an_unexpected_failure_is_retried_until_the_attempts_run_out(tmp_path):
    store = ContestStore(tmp_path)
    statuses = []
    for _ in range(MAX_ATTEMPTS):
        store.start_attempt(_competition())
        statuses.append(store.mark_failed_attempt("T1", "BadZipFile: truncated").status)

    assert statuses == [ContestStatus.RETRY] * (MAX_ATTEMPTS - 1) + [ContestStatus.FAILED]
    assert ContestStore(tmp_path).is_settled("T1")


def test_a_transient_failure_gives_its_attempt_back(tmp_path):
    store = ContestStore(tmp_path)
    for _ in range(MAX_ATTEMPTS + 2):
        store.start_attempt(_competition())
        store.mark_retry("T1", "HTTP 503")

    record = ContestStore(tmp_path).get("T1")
    assert record is not None
    assert record.status == ContestStatus.RETRY
    assert record.attempts == 0


def test_a_first_attempt_drops_findings_left_from_before(tmp_path):
    """The contest's entry was deleted to try it again: it is audited afresh."""
    store = ContestStore(tmp_path)
    store.save_findings("T1", [])

    store.start_attempt(_competition())

    assert store.load_findings("T1") is None


def test_a_retry_keeps_the_findings_of_the_last_attempt(tmp_path):
    store = ContestStore(tmp_path)
    store.start_attempt(_competition())
    store.save_findings("T1", [])
    store.mark_retry("T1", "HTTP 503")

    store.start_attempt(_competition())

    assert store.load_findings("T1") == []


def test_a_permanent_failure_is_settled_at_once(tmp_path):
    store = ContestStore(tmp_path)
    store.start_attempt(_competition())
    store.mark_failed("T1", "HTTP 422: Refused: test/Vault.t.sol")

    record = ContestStore(tmp_path).get("T1")
    assert record is not None
    assert record.status == ContestStatus.FAILED
    assert "test/Vault.t.sol" in record.detail


def test_shaped_findings_are_kept_for_a_retry(tmp_path):
    findings = [
        SubmittedFinding(title="F", description="D", severity="High", file_paths=["src/A.sol"])
    ]
    ContestStore(tmp_path).save_findings("T1", findings)

    assert ContestStore(tmp_path).load_findings("T1") == findings
    assert ContestStore(tmp_path).load_findings("T2") is None


def test_no_findings_is_kept_apart_from_none_saved(tmp_path):
    store = ContestStore(tmp_path)
    store.save_findings("T1", [])

    assert store.load_findings("T1") == []


def test_a_task_id_cannot_write_outside_the_findings_folder(tmp_path):
    store = ContestStore(tmp_path / "data")
    store.save_findings("../../escape", [])

    assert not (tmp_path / "escape.json").exists()
    assert store.load_findings("../../escape") == []


def test_the_state_reaches_the_disk_before_it_replaces_the_old_file(tmp_path, monkeypatch):
    """So a power loss leaves the old file or the new one, never an empty one."""
    calls = []
    monkeypatch.setattr(contest_state.os, "fsync", lambda fd: calls.append("fsync"))
    monkeypatch.setattr(contest_state.os, "replace", lambda src, dst: calls.append("replace"))

    ContestStore(tmp_path).start_attempt(_competition())

    assert calls == ["fsync", "replace"]


def test_an_unreadable_state_file_stops_the_agent(tmp_path):
    (tmp_path / "contests.json").write_text("{not json")

    with pytest.raises(StateFileError):
        ContestStore(tmp_path)


def test_a_second_run_cannot_take_the_lock(tmp_path):
    first = RunLock(tmp_path / "poll.lock")
    second = RunLock(tmp_path / "poll.lock")

    assert first.acquire()
    assert not second.acquire()

    first.release()
    assert second.acquire()
    second.release()
