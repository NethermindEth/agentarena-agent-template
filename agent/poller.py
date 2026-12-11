"""
`audit-agent poll`: list the live contests, audit and submit each new one this agent supports,
then wait as the platform asks before listing again. `--once` makes a single pass, for cron.

Each contest is submitted once. Its state is kept in `DATA_DIR` (agent/contest_state.py), so a
restart neither audits a handled contest again nor forgets one to retry.

A failed contest is given up only when trying again cannot help (`FailureKind`): a permanent
refusal or a passed deadline at once, an unexpected error or a run cut short after
`MAX_ATTEMPTS` of them. A failure that clears by itself or by the operator's action leaves it to
retry without counting, at least every few minutes; a contest leaves the listing at its deadline,
so retrying ends there.
"""

import logging
import time
from collections.abc import Callable, Iterable
from enum import Enum
from pathlib import Path

from agent.arena_client import (
    ArenaClient,
    ArenaRequestError,
    ArenaSetupError,
    InvalidApiKeyError,
)
from agent.contest_state import MAX_ATTEMPTS, ContestStatus, ContestStore
from agent.poll_timing import (
    delay_after_failure,
    delay_after_listing,
    delay_after_rate_limit,
    delay_before_retry,
)
from agent.run_lock import RunLock
from agent.services.auditor import AuditError, SolidityAuditor
from agent.task_run import TaskRunError, run_task
from agent.types import Competition

logger = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_FAILED = 1


def supports(language_profiles: Iterable[str], supported: frozenset[str]) -> bool:
    """
    Whether the agent audits a contest in `language_profiles`: every one of them is in
    `supported`. A contest without language profiles counts as supported.
    """
    return all(slug.lower() in supported for slug in language_profiles)


class FailureKind(Enum):
    """What a contest's failed attempt means for trying it again."""

    # Trying again cannot help: the contest is failed at once.
    PERMANENT = "permanent"
    # Clears by itself or by the operator's action: retried, and the attempt does not count.
    TRANSIENT = "transient"
    # Anything else (a bug, a bad zip, the disk): retried until `MAX_ATTEMPTS` attempts count.
    UNEXPECTED = "unexpected"


def classify_failure(error: Exception) -> FailureKind:
    """What a contest's attempt that failed with `error` means for trying it again."""
    # A task without files in scope, or a deadline too close or past.
    if isinstance(error, TaskRunError):
        return FailureKind.PERMANENT

    if isinstance(error, ArenaRequestError):
        # No answer, 429 or 5xx; a refused key or URL, which also stops the agent; or the Terms
        # notice, which the same submission passes once the operator accepts them.
        if error.is_transient or isinstance(error, ArenaSetupError) or is_terms_refusal(error):
            return FailureKind.TRANSIENT
        # A success the agent cannot read repeats until the platform or the agent changes.
        if error.status_code is not None and 200 <= error.status_code < 300:
            return FailureKind.UNEXPECTED
        # Any other refusal (403 outside the window, 404, 400, 422) is the same next time.
        return FailureKind.PERMANENT

    # The model provider's rate limit, quota, connection, timeout or server error.
    if isinstance(error, AuditError) and error.transient:
        return FailureKind.TRANSIENT

    return FailureKind.UNEXPECTED


def is_terms_refusal(error: ArenaRequestError) -> bool:
    """Whether `error` is the platform refusing submissions until the Terms are accepted."""
    return error.status_code == 403 and "terms" in error.detail.lower()


class Poller:
    """Polls the platform for `client`'s agent and runs each new contest it supports."""

    def __init__(
        self,
        client: ArenaClient,
        auditor: SolidityAuditor,
        store: ContestStore,
        supported: frozenset[str],
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.client = client
        self.auditor = auditor
        self.store = store
        self.supported = supported
        self._sleep = sleep
        self._clock = clock

    def run_forever(self) -> None:
        """
        Poll until stopped, sleeping as the platform's `Retry-After` asks, or less while a listed
        contest is left to retry, and backing off on a 429, a server error or no answer.

        Raises:
            ArenaSetupError: the platform refused the key, or the URL is not its API; polling
                again cannot help.
        """
        rate_limited = 0
        failed = 0
        while True:
            polled_at = self._clock()
            try:
                listing = self.client.list_competitions()
            except ArenaSetupError:
                raise
            except ArenaRequestError as error:
                if error.status_code == 429:
                    rate_limited += 1
                    failed = 0
                    delay = delay_after_rate_limit(rate_limited)
                    logger.warning(f"{_rate_limit_message(error)} Next poll in {delay} s.")
                else:
                    failed += 1
                    rate_limited = 0
                    delay = delay_after_failure(failed)
                    logger.warning(f"{error}. Next poll in {delay} s.")
                self._sleep(delay)
                continue

            rate_limited = 0
            failed = 0
            retry_pending = self.handle_contests(listing.competitions)

            delay = delay_after_listing(listing.retry_after)
            if retry_pending:
                delay = min(delay, delay_before_retry())

            # Counted from the poll, so a long audit does not push the next poll further out.
            wait = max(0.0, polled_at + delay - self._clock())
            reason = "a contest to retry, " if retry_pending else ""
            logger.info(f"Next poll in {wait:.0f} s ({reason}Retry-After: {listing.retry_after}).")
            self._sleep(wait)

    def run_once(self) -> int:
        """
        One pass: poll, then run each new contest. Returns the exit code: 1 when the poll
        failed, 0 otherwise; a contest's own failure is recorded in its state.

        Raises:
            ArenaSetupError: the platform refused the key, or the URL is not its API.
        """
        try:
            listing = self.client.list_competitions()
        except ArenaSetupError:
            raise
        except ArenaRequestError as error:
            message = _rate_limit_message(error) if error.status_code == 429 else f"{error}."
            logger.error(f"{message} The next run polls again.")
            return EXIT_FAILED

        self.handle_contests(listing.competitions)

        return EXIT_OK

    def handle_contests(self, competitions: list[Competition]) -> bool:
        """
        Run each of `competitions` that the agent supports and has not settled yet. Returns
        whether one of them is left to retry.
        """
        if not competitions:
            logger.info("No live contests.")
            return False

        logger.info(f"{len(competitions)} live contest(s).")
        for competition in competitions:
            if not supports(competition.language_profiles, self.supported):
                logger.info(
                    f"Skipping {_label(competition)}: its language profiles "
                    f"({', '.join(competition.language_profiles)}) are not all in "
                    f"SUPPORTED_LANGUAGE_PROFILES ({', '.join(sorted(self.supported)) or 'none'})."
                )
                continue

            record = self.store.get(competition.task_id)
            if record is not None and record.status != ContestStatus.RETRY:
                logger.debug(f"{_label(competition)}: already {record.status.value}.")
                continue

            # `mark_failed_attempt` fails a contest on its last counted attempt, so a contest to
            # retry that has used them all had its runs cut short, by a crash or a kill.
            if record is not None and record.attempts >= MAX_ATTEMPTS:
                detail = f"cut short {record.attempts} times"
                self.store.mark_failed(competition.task_id, detail)
                logger.error(f"{_label(competition)} was {detail} and is not tried again.")
                continue

            self._process(competition)

        return any(self._is_left_to_retry(competition) for competition in competitions)

    def _is_left_to_retry(self, competition: Competition) -> bool:
        """Whether `competition` is one this agent runs and its state says to retry it."""
        if not supports(competition.language_profiles, self.supported):
            return False

        record = self.store.get(competition.task_id)

        return record is not None and record.status == ContestStatus.RETRY

    def _process(self, competition: Competition) -> None:
        """
        Run one contest and record how it went. The findings kept by an earlier attempt are
        submitted only when the contest is `retry`; `start_attempt` drops them otherwise.
        """
        task_id = competition.task_id
        record = self.store.start_attempt(competition)
        logger.info(f"{_label(competition)}: counted attempt {record.attempts} of {MAX_ATTEMPTS}.")

        try:
            result = run_task(
                self.client,
                self.auditor,
                competition,
                lambda step, message: logger.info(f"{task_id}: {step}: {message}"),
                cache=self.store,
            )
        except InvalidApiKeyError:
            self.store.mark_retry(task_id, "stopped: the platform refused the API key")
            raise
        except KeyboardInterrupt:
            self.store.mark_retry(task_id, "stopped by the operator")
            raise
        except Exception as error:
            self._record_failure(competition, error)
            return

        if result.receipt is None:
            detail = "nothing to submit"
        else:
            detail = f"submitted, the platform stored {result.receipt.total_findings} findings"
            if result.without_file_paths:
                detail += ", without file paths after it refused them"
        self.store.mark_handled(task_id, detail)
        logger.info(f"{_label(competition)}: {detail}.")

    def _record_failure(self, competition: Competition, error: Exception) -> None:
        """Record a failed attempt as `classify_failure` says, and log it."""
        label = _label(competition)
        kind = classify_failure(error)
        if kind is FailureKind.PERMANENT:
            self.store.mark_failed(competition.task_id, str(error))
            logger.error(f"{label} failed and is not tried again: {error}")
            return

        if kind is FailureKind.TRANSIENT:
            self.store.mark_retry(competition.task_id, str(error))
            if isinstance(error, ArenaRequestError) and is_terms_refusal(error):
                # Only the operator can clear it, so it must not read as a passing hiccup.
                logger.error(
                    f"{label} was not submitted: {error.detail}. It is tried again at the next "
                    "poll and passes once they are accepted."
                )
            else:
                logger.warning(f"{label} failed for now, tried again at the next poll: {error}")
            return

        record = self.store.mark_failed_attempt(competition.task_id, str(error))
        # A traceback for a bug, the zip or the disk; the platform's errors say enough.
        traceback = not isinstance(error, ArenaRequestError)
        if record.status == ContestStatus.FAILED:
            logger.error(
                f"{label} failed {record.attempts} times and is not tried again: {error}",
                exc_info=traceback,
            )
        else:
            logger.warning(
                f"{label} failed ({record.attempts} of {MAX_ATTEMPTS} attempts), tried again at "
                f"the next poll: {error}",
                exc_info=traceback,
            )


def run_poll(
    client: ArenaClient,
    auditor: SolidityAuditor,
    data_dir: Path,
    supported: frozenset[str],
    *,
    once: bool,
) -> int:
    """
    Run `audit-agent poll`, or one pass with `once`, under the lock in `data_dir`. Returns the
    exit code; `poll` itself only returns when stopped by an error.

    Raises:
        ArenaSetupError: the platform refused the key, or the URL is not its API.
        StateFileError: the state file in `data_dir` cannot be read.
    """
    lock = RunLock(data_dir / "poll.lock")
    if not lock.acquire():
        if once:
            # A cron pass that starts while the last one is still auditing.
            logger.info(f"Another poll run holds {lock.path}; nothing to do.")
            return EXIT_OK
        logger.error(f"Another poll run holds {lock.path}; stop it first.")
        return EXIT_FAILED

    try:
        poller = Poller(client, auditor, ContestStore(data_dir), supported)
        if once:
            return poller.run_once()

        poller.run_forever()
        return EXIT_OK
    finally:
        lock.release()


def _rate_limit_message(error: ArenaRequestError) -> str:
    return (
        f"Rate limited ({error.detail}): every agent behind this IP shares 10 polls per 10 minutes."
    )


def _label(competition: Competition) -> str:
    """The contest as the log names it."""
    if competition.name:
        return f"Contest {competition.task_id} ({competition.name!r})"

    return f"Contest {competition.task_id}"
