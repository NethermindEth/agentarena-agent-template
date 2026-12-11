"""One task run on its own: the deadline checks around the audit."""

import pytest

from agent.task_run import DEADLINE_MARGIN_SECONDS, DeadlinePassedError, run_task
from tests.fake_platform import TASK_ID, FakeAuditor, FakePlatform


def _ignore(step: str, message: str) -> None:
    pass


def test_the_deadline_is_checked_again_before_submitting():
    """An audit that runs past the deadline sends nothing."""
    platform = FakePlatform()
    client = platform.client()
    # Before the audit, then after it, within the margin.
    times = iter([platform.deadline - 3600, platform.deadline - DEADLINE_MARGIN_SECONDS + 1])

    with pytest.raises(DeadlinePassedError):
        run_task(
            client,
            FakeAuditor(),
            client.task_links(TASK_ID),
            _ignore,
            clock=lambda: next(times),
        )

    assert platform.submissions == []


def test_a_run_without_the_deadline_check_submits_after_it():
    """TESTTASK takes findings at any time."""
    platform = FakePlatform(deadline=1)
    client = platform.client()

    result = run_task(
        client,
        FakeAuditor(),
        client.task_links(TASK_ID),
        _ignore,
        check_deadline=False,
    )

    assert result.receipt is not None
    assert len(platform.submissions) == 1
