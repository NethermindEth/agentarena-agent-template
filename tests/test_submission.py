"""Shaping the model's findings into a submission the platform accepts."""

import logging

import pytest

from agent.services.auditor import VulnerabilityFinding
from agent.submission import (
    MAX_FILES_PER_FINDING,
    MAX_FINDINGS_PER_SUBMISSION,
    FileRule,
    normalise_path,
    normalise_severity,
    shape_findings,
)
from agent.types import TaskResponse
from tests.profiles import SOLIDITY


def _task(**fields) -> TaskResponse:
    values = {
        "id": "1",
        "taskId": "LANGTASK",
        "title": "Contest",
        "description": "",
        "status": "approved",
        "selectedFiles": ["src/Vault.sol", "src/Token.sol"],
        "selectedProfiles": ["solidity"],
        "languageProfiles": [SOLIDITY.model_dump()],
    }
    values.update(fields)

    return TaskResponse.model_validate(values)


def _finding(title: str = "F", severity: str = "High", *paths: str) -> VulnerabilityFinding:
    return VulnerabilityFinding(
        title=title, description=f"About {title}", severity=severity, file_paths=list(paths)
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("High", "High"),
        ("Medium", "Medium"),
        ("Low", "Low"),
        ("Info", "Info"),
        ("Critical", "High"),
        ("CRITICAL", "High"),
        ("high", "High"),
        (" medium ", "Medium"),
        ("Moderate", "Medium"),
        ("Informational", "Info"),
        ("informational", "Info"),
        ("Gas", "Info"),
        ("Severe", "Info"),
        ("", "Info"),
    ],
)
def test_normalise_severity(raw, expected):
    assert normalise_severity(raw) == expected


def test_only_an_unknown_severity_is_warned_about(caplog):
    with caplog.at_level(logging.WARNING):
        normalise_severity("Critical")
        normalise_severity("Major")

    assert [record.getMessage() for record in caplog.records] == [
        "Unknown severity 'Major' sent as Info"
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("src/Vault.sol", "src/Vault.sol"),
        ("src/Vault.sol:21", "src/Vault.sol"),
        ("src/Vault.sol:21-30", "src/Vault.sol"),
        ("src/Vault.sol:21:5", "src/Vault.sol"),
        ("src/Vault.sol#L21-L30", "src/Vault.sol"),
        ("./src/Vault.sol", "src/Vault.sol"),
        ("/src/Vault.sol", "src/Vault.sol"),
        ("src\\Vault.sol", "src/Vault.sol"),
        ("src//Vault.sol", "src/Vault.sol"),
        ("`src/Vault.sol`", "src/Vault.sol"),
        ("../etc/passwd", None),
        ("src/../Vault.sol", None),
        ("", None),
        ("  ", None),
    ],
)
def test_normalise_path(raw, expected):
    assert normalise_path(raw) == expected


def test_a_finding_keeps_only_the_contest_source_files():
    shaped = shape_findings(
        [
            _finding(
                "F",
                "High",
                "src/Vault.sol:21",
                "test/Vault.t.sol",
                "lib/forge-std/src/Test.sol",
                "README.md",
                "src/lib/Math.sol",
            )
        ],
        FileRule.for_task(_task()),
    )

    assert shaped.findings[0].file_paths == ["src/Vault.sol", "src/lib/Math.sol"]
    assert shaped.dropped_paths == 3


def test_a_finding_left_without_files_is_still_sent():
    """The platform accepts `file_paths: []`, so the finding stays."""
    shaped = shape_findings([_finding("F", "High", "test/Vault.t.sol")], FileRule.for_task(_task()))

    assert len(shaped.findings) == 1
    assert shaped.findings[0].file_paths == []


def test_a_path_named_twice_is_kept_once():
    shaped = shape_findings(
        [_finding("F", "High", "src/Vault.sol", "src/Vault.sol:12")], FileRule.for_task(_task())
    )

    assert shaped.findings[0].file_paths == ["src/Vault.sol"]


def test_a_finding_names_at_most_fifty_files():
    paths = [f"src/F{n}.sol" for n in range(MAX_FILES_PER_FINDING + 5)]

    shaped = shape_findings([_finding("F", "High", *paths)], FileRule.for_task(_task()))

    assert shaped.findings[0].file_paths == paths[:MAX_FILES_PER_FINDING]


def test_a_too_long_path_is_dropped():
    long_path = "src/" + "a" * 1100 + ".sol"

    shaped = shape_findings([_finding("F", "High", long_path)], FileRule.for_task(_task()))

    assert shaped.findings[0].file_paths == []


def test_severities_are_sent_as_the_platform_takes_them():
    shaped = shape_findings(
        [_finding("A", "Critical"), _finding("B", "Informational"), _finding("C", "Low")],
        FileRule.for_task(_task()),
    )

    assert [finding.severity for finding in shaped.findings] == ["High", "Info", "Low"]
    assert shaped.severity_changes == 2


def test_the_most_severe_findings_are_kept_in_their_order():
    findings = [_finding(f"info{n}", "Info") for n in range(10)]
    findings += [_finding(f"low{n}", "Low") for n in range(10)]
    findings.insert(3, _finding("high", "Critical"))
    findings.append(_finding("medium", "Medium"))

    shaped = shape_findings(findings, FileRule.for_task(_task()))

    titles = [finding.title for finding in shaped.findings]
    assert len(titles) == MAX_FINDINGS_PER_SUBMISSION
    assert shaped.dropped_findings == 2
    # The two Info findings dropped are the last ones; the rest keep their order.
    assert titles == (
        ["info0", "info1", "info2", "high"]
        + [f"info{n}" for n in range(3, 8)]
        + [f"low{n}" for n in range(10)]
        + ["medium"]
    )


def test_a_contest_without_language_profiles_keeps_to_its_scope():
    """The platform then takes any admin-defined profile's files, which the agent cannot see."""
    rule = FileRule.for_task(_task(selectedProfiles=[], languageProfiles=[]))

    assert rule.accepts("src/Vault.sol")
    assert not rule.accepts("src/Other.sol")


def test_a_contest_without_profiles_or_scope_keeps_every_path():
    rule = FileRule.for_task(_task(selectedProfiles=[], languageProfiles=[], selectedFiles=[]))

    assert rule.accepts("anything/at/all.txt")


def test_a_contest_whose_profiles_did_not_resolve_accepts_no_file():
    """As the platform: profiles named but none known refuses every file."""
    rule = FileRule.for_task(_task(selectedProfiles=["solidity"], languageProfiles=[]))

    assert not rule.accepts("src/Vault.sol")
