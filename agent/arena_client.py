"""
The AgentArena agent API (Protocol V2): list the live contests, read a task, download its
repository and submit findings. Every request carries the agent's key in `X-API-Key`.

Error bodies are `{"detail": "<message>"}`; the client raises them as `ArenaRequestError` so a
refusal (a 422 naming the refused files, a 403 asking to accept the Terms) reaches the operator
instead of being swallowed.

Redirects are never followed: the key travels in a custom header, which httpx would send on to
another host.
"""

import logging
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType

import httpx
from pydantic import ValidationError

from agent.types import Competition, SubmissionReceipt, SubmittedFinding, TaskResponse

logger = logging.getLogger(__name__)

# The self-test task: never listed in the poll, but readable and submittable at any time.
TESTTASK_ID = "TESTTASK"

_USER_AGENT = "agentarena-agent-template/0.2.0"
_TIMEOUT = httpx.Timeout(60.0, connect=10.0)
_DOWNLOAD_CHUNK_BYTES = 1024 * 1024
# Ends the detail of an answer that is a web page, not the agent API.
_WEB_PAGE = " (a web page, not the agent API)"


class ArenaRequestError(Exception):
    """
    A request the platform refused or did not answer. `status_code` is None when no answer came
    (network error or timeout); `detail` is the platform's message, or the error otherwise.
    """

    def __init__(self, action: str, status_code: int | None, detail: str):
        status = "no answer" if status_code is None else f"HTTP {status_code}"
        super().__init__(f"{action}: {status}: {detail}")
        self.action = action
        self.status_code = status_code
        self.detail = detail

    @property
    def is_transient(self) -> bool:
        """
        Whether the same request may succeed later unchanged: no answer, rate limited (429) or
        a server error. A success whose body the agent cannot read is not: it repeats until the
        platform or the agent changes.
        """
        code = self.status_code

        return code is None or code == 429 or code >= 500


class ArenaSetupError(ArenaRequestError):
    """
    An answer that shows a setting is wrong: nothing passes until the operator fixes it, so the
    agent stops. `ADVICE` says what to fix.
    """

    ADVICE = ""


class InvalidApiKeyError(ArenaSetupError):
    """401: the key is unknown or inactive, or a newer key replaced it."""

    ADVICE = (
        "The platform refused AGENTARENA_API_KEY: it is wrong, it was regenerated on the "
        "dashboard, which stops the previous key at once, or the account is not active (sign "
        "in to check). Generate a key on the dashboard (Agent configuration, API key), set "
        "AGENTARENA_API_KEY to it and start again."
    )


class WrongApiUrlError(ArenaSetupError):
    """
    The contest listing answered with a redirect, 404 or 405: `AGENTARENA_API_URL` is not the
    platform's API, such as the URL with `/api` pasted after it, or the frontend's URL, which
    answers 404 with a web page.
    """

    ADVICE = (
        "AGENTARENA_API_URL does not point at the platform's agent API. Set it to the Base URL "
        'under "How to connect your agent" on the dashboard, without /api after it, and start '
        "again."
    )


@dataclass(frozen=True)
class CompetitionListing:
    """The live contests, and the raw `Retry-After` header: seconds until the list can change."""

    competitions: list[Competition]
    retry_after: str | None


class ArenaClient:
    """A client for the platform's agent API at `api_url`, the dashboard's "Base URL"."""

    def __init__(self, api_url: str, api_key: str, http: httpx.Client | None = None):
        self.api_url = api_url.rstrip("/")
        self._http = http or httpx.Client(timeout=_TIMEOUT)
        self._headers = {"X-API-Key": api_key, "User-Agent": _USER_AGENT}

    def __enter__(self) -> "ArenaClient":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying HTTP connections."""
        self._http.close()

    @property
    def competitions_url(self) -> str:
        """Where the live contests are listed."""
        return f"{self.api_url}/api/agents/competitions"

    def task_links(self, task_id: str) -> Competition:
        """
        The links of `task_id` as the listing would give them. For TESTTASK, which the listing
        never holds.
        """
        return Competition(
            name=task_id,
            task_id=task_id,
            task_repository_url=f"{self.api_url}/api/task-repository/{task_id}",
            task_details_url=f"{self.api_url}/api/task-details/{task_id}",
            post_findings_url=f"{self.api_url}/api/agents/process_findings",
        )

    def list_competitions(self) -> CompetitionListing:
        """
        The contests live now. Limited to 10 requests per 10 minutes per caller IP, shared by
        every agent behind it.

        Raises:
            InvalidApiKeyError: on 401.
            WrongApiUrlError: on a redirect, 404 or 405.
            ArenaRequestError: on any other failure.
        """
        action = "Listing the live contests"
        try:
            response = self._request(action, "GET", self.competitions_url)
        except ArenaRequestError as error:
            if _means_wrong_api_url(error.status_code):
                raise WrongApiUrlError(action, error.status_code, error.detail) from error
            raise

        entries = _json(action, response)
        if not isinstance(entries, list):
            raise ArenaRequestError(action, response.status_code, "the answer is not a list")

        competitions: list[Competition] = []
        for entry in entries:
            try:
                competitions.append(Competition.model_validate(entry))
            except ValidationError as e:
                logger.warning(f"Ignoring a contest entry the agent cannot read: {entry!r} ({e})")

        return CompetitionListing(
            competitions=competitions, retry_after=response.headers.get("Retry-After")
        )

    def task_details(self, url: str) -> TaskResponse:
        """
        The task at `url`: scope, docs, deadline and language profiles. Refused with 403 outside
        the contest's window, TESTTASK aside.

        Raises:
            InvalidApiKeyError: on 401.
            ArenaRequestError: on any other failure.
        """
        action = "Reading the task details"
        response = self._request(action, "GET", url)

        try:
            return TaskResponse.model_validate(_json(action, response))
        except ValidationError as e:
            raise ArenaRequestError(action, response.status_code, f"unexpected answer: {e}") from e

    def download_repository(self, url: str, destination: Path) -> int:
        """
        Stream the task's repository zip from `url` into `destination` and return its size in
        bytes. It is GitHub's zipball of the task's commit, with one top folder.

        Raises:
            InvalidApiKeyError: on 401.
            ArenaRequestError: on any other failure.
        """
        action = "Downloading the repository"
        size = 0
        try:
            with self._http.stream(
                "GET", url, headers=self._headers, follow_redirects=False
            ) as response:
                if response.status_code != 200:
                    response.read()
                    _raise_for_status(action, response)

                with destination.open("wb") as archive:
                    for chunk in response.iter_bytes(_DOWNLOAD_CHUNK_BYTES):
                        archive.write(chunk)
                        size += len(chunk)
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            raise ArenaRequestError(action, None, str(e) or type(e).__name__) from e

        return size

    def submit_findings(
        self, url: str, task_id: str, findings: list[SubmittedFinding]
    ) -> SubmissionReceipt:
        """
        Submit `findings` for `task_id`. A submission replaces the agent's earlier one for the
        task, and an empty list withdraws it.

        Raises:
            InvalidApiKeyError: on 401.
            ArenaRequestError: on any other failure: 400 for too many findings, 403 outside the
                window or before the Terms are accepted, 404 for an unknown task, 422 for a bad
                value or a file outside the task's language profiles, 429 past the rate limit.
        """
        action = f"Submitting findings for {task_id}"
        body = {"task_id": task_id, "findings": [finding.model_dump() for finding in findings]}
        response = self._request(action, "POST", url, json=body)

        try:
            return SubmissionReceipt.model_validate(_json(action, response))
        except ValidationError as e:
            raise ArenaRequestError(action, response.status_code, f"unexpected answer: {e}") from e

    def _request(
        self, action: str, method: str, url: str, json: object | None = None
    ) -> httpx.Response:
        """Send one request, with `json` as its body when given; raise unless it gets a 2xx."""
        logger.debug(f"{method} {url}")
        try:
            response = self._http.request(
                method, url, headers=self._headers, json=json, follow_redirects=False
            )
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            raise ArenaRequestError(action, None, str(e) or type(e).__name__) from e

        _raise_for_status(action, response)

        return response


def _raise_for_status(action: str, response: httpx.Response) -> None:
    """Raise the platform's refusal, with its `detail`, unless `response` is a 2xx."""
    if response.is_success:
        return

    detail = _detail(response)
    if response.status_code == 401:
        raise InvalidApiKeyError(action, 401, detail)

    raise ArenaRequestError(action, response.status_code, detail)


def missed_agent_api(error: ArenaRequestError) -> bool:
    """
    Whether a request for a known route answered as if the agent API were not there: a
    redirect, 405, a web page, or FastAPI's own 404 for no route, "Not Found" (the platform's
    404s for a missing task name it).
    """
    code = error.status_code
    if code is None:
        return False

    if 300 <= code < 400 or code == 405:
        return True

    return code == 404 and (error.detail == "Not Found" or error.detail.endswith(_WEB_PAGE))


def _means_wrong_api_url(status_code: int | None) -> bool:
    """Whether the listing's `status_code` says the request did not reach the agent API."""
    if status_code is None:
        return False

    return 300 <= status_code < 400 or status_code in (404, 405)


def _detail(response: httpx.Response) -> str:
    """
    The `detail` of an error body, or the start of the body when it has none; for a redirect,
    where it points; for a web page, its status and that it is one.
    """
    if response.is_redirect:
        return f"redirected to {response.headers.get('Location')}"

    # A web page, such as the frontend's 404 or a proxy's error page, says nothing a log line
    # can use; its markup would bury the advice that follows.
    if "html" in response.headers.get("Content-Type", "").lower():
        return f"{response.reason_phrase}{_WEB_PAGE}"

    try:
        body = response.json()
    except ValueError:
        return response.text[:500] or response.reason_phrase

    if isinstance(body, dict) and isinstance(body.get("detail"), str):
        return body["detail"]

    return str(body)[:500]


def _json(action: str, response: httpx.Response) -> object:
    """The JSON body of a successful `response`."""
    try:
        return response.json()
    except ValueError as e:
        raise ArenaRequestError(action, response.status_code, "the answer is not JSON") from e
