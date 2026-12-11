"""The platform client against a fake platform: headers, errors, downloads and redirects."""

import httpx
import pytest

from agent.arena_client import ArenaRequestError, InvalidApiKeyError, WrongApiUrlError
from agent.types import SubmittedFinding
from tests.fake_platform import AGENT_KEY, TASK_ID, FakePlatform, refusal

FINDINGS = [
    SubmittedFinding(title="F", description="D", severity="High", file_paths=["src/Vault.sol"])
]


def _call(route: str, platform: FakePlatform, tmp_path) -> object:
    """Make `route`'s request through a client for `platform`."""
    client = platform.client()
    links = client.task_links(TASK_ID)
    if route == "listing":
        return client.list_competitions()
    if route == "details":
        return client.task_details(links.task_details_url)
    if route == "repository":
        return client.download_repository(links.task_repository_url, tmp_path / "repository.zip")

    return client.submit_findings(links.post_findings_url, TASK_ID, FINDINGS)


ROUTES = ["listing", "details", "repository", "submission"]


def test_every_request_carries_the_key(tmp_path):
    platform = FakePlatform()

    for route in ROUTES:
        _call(route, platform, tmp_path)

    assert len(platform.requests) == len(ROUTES)
    assert all(request.headers["X-API-Key"] == AGENT_KEY for request in platform.requests)


@pytest.mark.parametrize("route", ROUTES)
def test_a_refused_key_raises_invalid_api_key(tmp_path, route):
    platform = FakePlatform()
    platform.queue(route, refusal(401, "Invalid API key"))

    with pytest.raises(InvalidApiKeyError) as raised:
        _call(route, platform, tmp_path)

    assert raised.value.status_code == 401
    assert raised.value.detail == "Invalid API key"


def test_the_listing_passes_retry_after_through(tmp_path):
    listing = _call("listing", FakePlatform(), tmp_path)

    assert listing.retry_after == "120"
    assert [competition.task_id for competition in listing.competitions] == [TASK_ID]


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (refusal(422, "Findings may only name source files. Refused: a.t.sol."), None),
        (refusal(422, [{"loc": ["body"], "msg": "bad"}]), "{'detail': [{'loc': ['body']"),
    ],
    ids=["detail-string", "detail-list"],
)
def test_the_refusal_detail_is_extracted(tmp_path, answer, expected):
    platform = FakePlatform()
    platform.queue("submission", answer)

    with pytest.raises(ArenaRequestError) as raised:
        _call("submission", platform, tmp_path)

    assert raised.value.status_code == 422
    detail = raised.value.detail
    if expected is None:
        assert detail == "Findings may only name source files. Refused: a.t.sol."
    else:
        assert detail.startswith(expected)


def test_a_refused_download_raises_with_the_detail_and_writes_nothing(tmp_path):
    platform = FakePlatform()
    platform.queue("repository", refusal(403, "Task is not active anymore"))

    with pytest.raises(ArenaRequestError) as raised:
        _call("repository", platform, tmp_path)

    assert raised.value.status_code == 403
    assert raised.value.detail == "Task is not active anymore"
    assert not (tmp_path / "repository.zip").exists()


@pytest.mark.parametrize("route", ["details", "repository"])
def test_redirects_are_not_followed_even_by_a_client_that_would(tmp_path, route):
    """The key would travel on to the redirect's host."""
    platform = FakePlatform()
    elsewhere = "https://elsewhere.test/collect"
    platform.queue(route, refusal(302, "Found", headers={"Location": elsewhere}))
    client = platform.client(follow_redirects=True)
    links = client.task_links(TASK_ID)

    with pytest.raises(ArenaRequestError) as raised:
        if route == "details":
            client.task_details(links.task_details_url)
        else:
            client.download_repository(links.task_repository_url, tmp_path / "repository.zip")

    assert raised.value.status_code == 302
    assert elsewhere in raised.value.detail
    assert [request.url.host for request in platform.requests] == ["backend.test"]


@pytest.mark.parametrize("status_code", [301, 302, 307, 404, 405])
def test_a_listing_that_misses_the_agent_api_means_a_wrong_url(tmp_path, status_code):
    platform = FakePlatform()
    platform.queue("listing", refusal(status_code, "Not here", headers={"Location": "/login"}))

    with pytest.raises(WrongApiUrlError) as raised:
        _call("listing", platform, tmp_path)

    assert raised.value.status_code == status_code


def test_a_web_page_is_named_not_quoted(tmp_path):
    """Such as the frontend's 404 when AGENTARENA_API_URL is the frontend's address."""
    platform = FakePlatform()
    page = "<!DOCTYPE html><html><head><title>404</title></head><body>Not found</body></html>"
    platform.queue(
        "listing",
        httpx.Response(404, text=page, headers={"Content-Type": "text/html; charset=utf-8"}),
    )

    with pytest.raises(WrongApiUrlError) as raised:
        _call("listing", platform, tmp_path)

    assert raised.value.detail == "Not Found (a web page, not the agent API)"


def test_a_404_on_a_task_is_not_a_wrong_url(tmp_path):
    platform = FakePlatform()
    platform.queue("details", refusal(404, "Task not found"))

    with pytest.raises(ArenaRequestError) as raised:
        _call("details", platform, tmp_path)

    assert not isinstance(raised.value, WrongApiUrlError)
