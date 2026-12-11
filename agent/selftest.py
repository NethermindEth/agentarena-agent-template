"""
`audit-agent selftest`: a dry run on TESTTASK through the real endpoints, the same run a live
contest gets: task details, repository download, audit and submission.

TESTTASK is never listed in the poll, but any key can read it and submit to it at any time. Its
findings are stored and shown as delivered on the dashboard, and never judged.
"""

from agent.arena_client import (
    TESTTASK_ID,
    ArenaClient,
    ArenaRequestError,
    InvalidApiKeyError,
    WrongApiUrlError,
    missed_agent_api,
)
from agent.services.auditor import AuditError, SolidityAuditor
from agent.task_run import STEPS, TaskRunError, run_task

EXIT_OK = 0
EXIT_FAILED = 1
# A refused key, or an AGENTARENA_API_URL that misses the agent API.
EXIT_SETUP = 2

_STEP_TITLES = {
    "details": "Task details",
    "repository": "Repository download",
    "audit": "Audit",
    "submission": "Submission",
}


def run_selftest(client: ArenaClient, auditor: SolidityAuditor) -> int:
    """Run the TESTTASK dry run, printing each step's result. Returns the exit code."""
    print(f"Self-test: {TESTTASK_ID} through {client.api_url}")
    completed: list[str] = []

    def report(step: str, message: str) -> None:
        completed.append(step)
        print(f"{_step_heading(step)}: OK, {message}")

    try:
        run_task(
            client,
            auditor,
            client.task_links(TESTTASK_ID),
            report,
            check_deadline=False,
            # Proves the submission path even when the model finds nothing; there is nothing on
            # TESTTASK worth keeping.
            submit_empty=True,
        )
    except InvalidApiKeyError as error:
        print(f"{_step_heading(_failed_step(completed))}: FAILED, {error}")
        print(InvalidApiKeyError.ADVICE)
        return EXIT_SETUP
    except ArenaRequestError as error:
        print(f"{_step_heading(_failed_step(completed))}: FAILED, {error}")
        # The task details are the run's first request, so they are where a wrong URL shows.
        if not completed and missed_agent_api(error):
            print(WrongApiUrlError.ADVICE)
            return EXIT_SETUP
        return EXIT_FAILED
    except (AuditError, TaskRunError) as error:
        print(f"{_step_heading(_failed_step(completed))}: FAILED, {error}")
        return EXIT_FAILED
    except Exception as error:
        print(f"{_step_heading(_failed_step(completed))}: FAILED, {type(error).__name__}: {error}")
        return EXIT_FAILED

    print(
        f"\nDone. {TESTTASK_ID} findings are stored and shown as delivered on your dashboard, "
        "but they are never judged.\nThe Agent page (sidebar: Account > Agent) now shows your "
        "agent as Connected."
    )

    return EXIT_OK


def _failed_step(completed: list[str]) -> str:
    """The step that was running when the run failed: the first one that did not report."""
    return next((step for step in STEPS if step not in completed), STEPS[-1])


def _step_heading(step: str) -> str:
    return f"[{STEPS.index(step) + 1}/{len(STEPS)}] {_STEP_TITLES[step]}"
