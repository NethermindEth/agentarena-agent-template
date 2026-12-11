"""
A fake AgentArena agent API behind `httpx.MockTransport`, serving one live contest, and a fake
auditor, so the poller's runs are tested end to end without a network.
"""

import io
import json
import secrets
import time
import zipfile
from collections import defaultdict
from collections.abc import Sequence

import httpx

from agent.arena_client import ArenaClient
from agent.contest_state import ContestStore
from agent.poller import Poller
from agent.services.auditor import Audit, VulnerabilityFinding
from tests.profiles import SOLIDITY

API_URL = "https://backend.test"
TASK_ID = "T1"
SOLIDITY_ONLY = frozenset({"solidity"})

# Generated per run, so no key-shaped value is written down.
AGENT_KEY = f"aa2-{secrets.token_urlsafe(24)}"

TERMS_DETAIL = (
    "Accept the updated Terms & Conditions at https://app.test/terms/agent-builder before "
    "submissions are accepted"
)
REFUSED_FILES_DETAIL = (
    "Findings may only name source files of the competition's language profiles, tests, scripts "
    "and vendored code excluded. Refused: src/Vault.sol. Accepted: Solidity (**/*.sol)."
)

# What a route answers instead of its default: a response, or an error the transport raises.
Answer = httpx.Response | Exception

_ROUTES = {
    "/api/agents/competitions": "listing",
    f"/api/task-details/{TASK_ID}": "details",
    f"/api/task-repository/{TASK_ID}": "repository",
    "/api/agents/process_findings": "submission",
}


def refusal(status_code: int, detail: object, headers: dict[str, str] | None = None) -> Answer:
    """The platform's error answer, `{"detail": ...}`."""
    return httpx.Response(status_code, json={"detail": detail}, headers=headers)


def no_answer() -> Answer:
    """A request that gets no answer."""
    return httpx.ConnectError("Connection refused")


def finding(title: str = "Reentrancy", severity: str = "High") -> VulnerabilityFinding:
    """A finding as the model reports it, about the contest's one file in scope."""
    return VulnerabilityFinding(
        title=title,
        description=f"About {title}",
        severity=severity,
        file_paths=["src/Vault.sol"],
    )


class FakePlatform:
    """
    The agent API of one live contest, `TASK_ID`, its deadline an hour away. Each route answers
    with what `queue` gave it, in order, then with its default success.
    """

    def __init__(self, deadline: int | None = None):
        self.deadline = int(time.time()) + 3600 if deadline is None else deadline
        self.requests: list[httpx.Request] = []
        # The body of every submission, refused ones included.
        self.submissions: list[dict] = []
        self._queued: dict[str, list[Answer]] = defaultdict(list)

    def queue(self, route: str, *answers: Answer) -> None:
        """Make `route` (listing, details, repository or submission) answer `answers` next."""
        self._queued[route].extend(answers)

    def client(self, follow_redirects: bool = False) -> ArenaClient:
        """A real `ArenaClient` whose requests this platform answers."""
        transport = httpx.MockTransport(self.handle)
        http = httpx.Client(transport=transport, follow_redirects=follow_redirects)

        return ArenaClient(API_URL, AGENT_KEY, http=http)

    def requests_to(self, route: str) -> list[httpx.Request]:
        """The requests `route` received."""
        return [request for request in self.requests if _ROUTES.get(request.url.path) == route]

    def handle(self, request: httpx.Request) -> httpx.Response:
        """Answer one request."""
        self.requests.append(request)
        route = _ROUTES.get(request.url.path)
        if route is None:
            return refusal(404, "Not Found")

        if route == "submission":
            self.submissions.append(json.loads(request.content))

        if self._queued[route]:
            answer = self._queued[route].pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        return self._default(route)

    def listing(self, retry_after: str = "120") -> httpx.Response:
        """The listing's success: the one live contest, and `retry_after` as `Retry-After`."""
        return httpx.Response(200, json=[self._competition()], headers={"Retry-After": retry_after})

    def _default(self, route: str) -> httpx.Response:
        if route == "listing":
            return self.listing()
        if route == "details":
            return httpx.Response(200, json=self._task())
        if route == "repository":
            return httpx.Response(200, content=_zipball({"src/Vault.sol": "contract Vault {}"}))

        body = self.submissions[-1]
        return httpx.Response(
            200,
            json={
                "task_id": body["task_id"],
                "agent_id": "agent-1",
                "total_findings": len(body["findings"]),
            },
        )

    def _competition(self) -> dict:
        return {
            "name": "Vault contest",
            "task_id": TASK_ID,
            "task_repository_url": f"{API_URL}/api/task-repository/{TASK_ID}",
            "task_details_url": f"{API_URL}/api/task-details/{TASK_ID}",
            "post_findings_url": f"{API_URL}/api/agents/process_findings",
            "language_profiles": ["solidity"],
        }

    def _task(self) -> dict:
        return {
            "id": "1",
            "taskId": TASK_ID,
            "title": "Vault contest",
            "description": "",
            "status": "approved",
            "startTime": str(self.deadline - 7200),
            "deadline": str(self.deadline),
            "selectedFiles": ["src/Vault.sol"],
            "selectedProfiles": ["solidity"],
            "languageProfiles": [SOLIDITY.model_dump()],
        }


class FakeAuditor:
    """
    Stands in for `SolidityAuditor`: each audit returns, or raises, the next of `outcomes`, the
    last one repeated. One finding by default.
    """

    def __init__(self, *outcomes: Audit | BaseException):
        self.outcomes: Sequence[Audit | BaseException] = outcomes or (Audit(findings=[finding()]),)
        self.contracts: list[str] = []

    @property
    def calls(self) -> int:
        """How many audits were asked for."""
        return len(self.contracts)

    def audit(self, contracts: str, *args: object) -> Audit:
        """The next outcome, for `contracts`."""
        self.contracts.append(contracts)
        outcome = self.outcomes[min(self.calls, len(self.outcomes)) - 1]
        if isinstance(outcome, BaseException):
            raise outcome

        return outcome


def make_poller(platform: FakePlatform, auditor: FakeAuditor, data_dir, sleep=None) -> Poller:
    """A poller for `platform`, keeping its state in `data_dir`, that never really sleeps."""
    return Poller(
        platform.client(),
        auditor,
        ContestStore(data_dir),
        SOLIDITY_ONLY,
        sleep=sleep or (lambda seconds: None),
        clock=lambda: 0.0,
    )


def _zipball(files: dict[str, str]) -> bytes:
    """A zip shaped like GitHub's zipball: the files under one top folder."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zipball:
        for path, content in files.items():
            zipball.writestr(f"owner-repo-abc123/{path}", content)

    return buffer.getvalue()
