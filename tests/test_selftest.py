"""The self-test's exit code and advice when its first request, the task details, fails."""

import httpx
import pytest

from agent.arena_client import ArenaClient, InvalidApiKeyError, WrongApiUrlError
from agent.selftest import EXIT_FAILED, EXIT_SETUP, run_selftest
from tests.fake_platform import AGENT_KEY, API_URL, FakeAuditor, refusal


def _client(answer: httpx.Response) -> ArenaClient:
    """A client whose every request gets `answer`."""
    http = httpx.Client(transport=httpx.MockTransport(lambda request: answer))

    return ArenaClient(API_URL, AGENT_KEY, http=http)


@pytest.mark.parametrize(
    "answer",
    [
        refusal(404, "Not Found"),
        httpx.Response(404, html="<!DOCTYPE html><html><body>404</body></html>"),
        httpx.Response(307, headers={"Location": "https://app.test/login"}),
        refusal(405, "Method Not Allowed"),
    ],
    ids=["no-route", "web-page", "redirect", "405"],
)
def test_a_url_that_misses_the_agent_api_gets_the_url_advice(answer, capsys):
    exit_code = run_selftest(_client(answer), FakeAuditor())

    output = capsys.readouterr().out
    assert exit_code == EXIT_SETUP
    assert "[1/4] Task details: FAILED" in output
    assert WrongApiUrlError.ADVICE in output


def test_a_missing_test_task_is_a_plain_failure(capsys):
    exit_code = run_selftest(_client(refusal(404, "Task not found")), FakeAuditor())

    assert exit_code == EXIT_FAILED
    assert WrongApiUrlError.ADVICE not in capsys.readouterr().out


def test_a_refused_key_gets_the_key_advice(capsys):
    exit_code = run_selftest(_client(refusal(401, "Invalid API key")), FakeAuditor())

    assert exit_code == EXIT_SETUP
    assert InvalidApiKeyError.ADVICE in capsys.readouterr().out
