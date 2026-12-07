"""
Core service for auditing Solidity contracts using OpenAI.
"""

import json
import logging

import openai
from openai import OpenAI
from pydantic import BaseModel, Field, ValidationError

from agent.services.prompts.audit_prompt import AUDIT_PROMPT

logger = logging.getLogger(__name__)


class AuditError(Exception):
    """
    The model could not be asked, or its answer was not the findings JSON. `transient` when the
    provider's failure clears by itself or once the operator acts: a rate limit or an exhausted
    quota, no connection, a timeout, or a server error.
    """

    def __init__(self, message: str, *, transient: bool = False):
        super().__init__(message)
        self.transient = transient


class VulnerabilityFinding(BaseModel):
    """Model representing a single vulnerability finding."""

    title: str = Field(..., description="Title of the vulnerability")
    description: str = Field(..., description="Detailed description of the vulnerability")
    # Kept a free string so one odd value does not void the whole answer; the submission
    # normalises it (agent/submission.py).
    severity: str = Field(..., description="Severity level: High, Medium, Low or Info")
    file_paths: list[str] = Field(
        default_factory=list, description="Repo-relative paths of the files the finding is about"
    )


class Audit(BaseModel):
    """Model representing the complete audit response."""

    findings: list[VulnerabilityFinding] = Field(
        default_factory=list, description="List of vulnerability findings"
    )


class SolidityAuditor:
    """Service for auditing Solidity contracts using OpenAI."""

    def __init__(self, api_key: str, model: str):
        """
        Initialize the auditor with OpenAI credentials.

        Args:
            api_key: OpenAI API key
            model: OpenAI model to use
        """
        self.model = model
        self.client = OpenAI(api_key=api_key)

    def audit_files(
        self,
        contracts: str,
        docs: str = "",
        additional_links: list[str] | None = None,
        additional_docs: str | None = None,
        qa_responses: list | None = None,
    ) -> Audit:
        """
        Audit Solidity contracts and return structured findings, or no findings when the audit
        fails (the error is logged). Local mode relies on this; use `audit` to see the failure.

        Args:
            contracts: String containing all contract code
            docs: String containing documentation
            additional_links: List of additional reference links
            additional_docs: Additional documentation text
            qa_responses: List of question-answer pairs

        Returns:
            Audit object containing the findings
        """
        try:
            return self.audit(contracts, docs, additional_links, additional_docs, qa_responses)
        except Exception as e:
            logger.error(f"Error during audit: {e}", exc_info=True)
            return Audit(findings=[])

    def audit(
        self,
        contracts: str,
        docs: str = "",
        additional_links: list[str] | None = None,
        additional_docs: str | None = None,
        qa_responses: list | None = None,
    ) -> Audit:
        """
        Audit Solidity contracts and return structured findings.

        Raises:
            AuditError: the OpenAI request failed or its answer is not the findings JSON, so an
                empty audit is never mistaken for a clean one.
        """
        audit_prompt = AUDIT_PROMPT.format(
            contracts=contracts,
            docs=docs,
            additional_links=_links_section(additional_links or []),
            additional_docs=additional_docs or "",
            qa_responses=_qa_section(qa_responses or []),
        )

        logger.info("Sending audit request to OpenAI")
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {
                        "role": "system",
                        "content": "You are an expert Solidity smart contract auditor.",
                    },
                    {"role": "user", "content": audit_prompt},
                ],
                response_format={"type": "json_object"},
            )
        except Exception as e:
            raise AuditError(f"OpenAI request failed: {e}", transient=_is_transient(e)) from e

        result_text = response.choices[0].message.content or ""
        logger.debug("Received audit response from OpenAI")

        try:
            validated_result = Audit(**json.loads(result_text))
        except json.JSONDecodeError as e:
            logger.debug(f"Raw response: {result_text}")
            raise AuditError(f"Failed to parse JSON response: {e}") from e
        except (TypeError, ValidationError) as e:
            raise AuditError(f"Validation error with audit response: {e}") from e

        findings_dict = [finding.model_dump(mode="json") for finding in validated_result.findings]
        logger.info(f"Audit result: {json.dumps(findings_dict, indent=2)}")

        logger.info(f"Audit completed successfully with {len(validated_result.findings)} findings")
        return validated_result


def _is_transient(error: Exception) -> bool:
    """
    Whether the OpenAI request failed in a way that clears by itself or once the operator acts:
    a rate limit or an exhausted quota (both 429), no connection, a timeout, or a server error.
    """
    if isinstance(error, (openai.RateLimitError, openai.APIConnectionError)):
        return True

    return isinstance(error, openai.APIStatusError) and (
        error.status_code == 408 or error.status_code >= 500
    )


def _qa_section(qa_responses: list) -> str:
    """The Q&A pairs for the prompt's Q&A section, or nothing when there are none."""
    return "".join(f"Q: {qa.question}\nA: {qa.answer}\n\n" for qa in qa_responses)


def _links_section(additional_links: list[str]) -> str:
    """The links for the prompt's links section, or nothing when there are none."""
    return "".join(f"- {link}\n" for link in additional_links)
