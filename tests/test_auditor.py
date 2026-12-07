"""The auditor's prompt and how it reports the model provider's failures."""

from types import SimpleNamespace

import httpx
import openai
import pytest

from agent.services.auditor import AuditError, SolidityAuditor
from agent.types import QAPair

_REQUEST = httpx.Request("POST", "https://api.openai.test/v1/chat/completions")


def _status_error(error_class: type[openai.APIStatusError], status_code: int, body=None):
    response = httpx.Response(status_code, request=_REQUEST)

    return error_class(f"HTTP {status_code}", response=response, body=body)


class _Completions:
    """Stands in for `client.chat.completions`: raises `error`, or answers `content`."""

    def __init__(self, error: Exception | None = None, content: str = '{"findings": []}'):
        self.error = error
        self.content = content
        self.prompts: list[str] = []

    def create(self, **request):
        self.prompts.append(request["messages"][-1]["content"])
        if self.error is not None:
            raise self.error

        message = SimpleNamespace(content=self.content)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def _auditor(completions: _Completions) -> SolidityAuditor:
    auditor = SolidityAuditor("unused", "test-model")
    auditor.client = SimpleNamespace(chat=SimpleNamespace(completions=completions))

    return auditor


@pytest.mark.parametrize(
    "error",
    [
        _status_error(openai.RateLimitError, 429),
        _status_error(openai.RateLimitError, 429, {"error": {"code": "insufficient_quota"}}),
        openai.APIConnectionError(request=_REQUEST),
        openai.APITimeoutError(request=_REQUEST),
        _status_error(openai.InternalServerError, 503),
    ],
    ids=["rate-limit", "quota", "connection", "timeout", "server-error"],
)
def test_a_provider_failure_that_clears_is_transient(error):
    with pytest.raises(AuditError) as raised:
        _auditor(_Completions(error)).audit("contract A {}")

    assert raised.value.transient


@pytest.mark.parametrize(
    "error",
    [
        _status_error(openai.AuthenticationError, 401),
        _status_error(openai.BadRequestError, 400),
        _status_error(openai.NotFoundError, 404),
    ],
    ids=["auth", "bad-request", "unknown-model"],
)
def test_any_other_provider_failure_is_not_transient(error):
    with pytest.raises(AuditError) as raised:
        _auditor(_Completions(error)).audit("contract A {}")

    assert not raised.value.transient


def test_an_answer_that_is_not_json_is_not_transient():
    with pytest.raises(AuditError) as raised:
        _auditor(_Completions(content="not json")).audit("contract A {}")

    assert not raised.value.transient


def test_each_section_heading_appears_once():
    completions = _Completions()

    _auditor(completions).audit(
        "contract A {}",
        additional_links=["https://docs.test"],
        additional_docs="The vault holds ETH.",
        qa_responses=[QAPair(question="Upgradeable?", answer="No")],
    )

    (prompt,) = completions.prompts
    for heading in ("## Additional Documentation", "## Additional Links", "## Q&A Information"):
        assert prompt.count(heading) == 1
    assert "- https://docs.test\n" in prompt
    assert "Q: Upgradeable?\nA: No\n" in prompt
