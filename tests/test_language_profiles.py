"""The agent's copy of the platform's glob matcher and source-file rule."""

import itertools
import sys
from pathlib import PurePosixPath

import pytest

from agent.language_profiles import full_match, is_source_file
from tests.profiles import DOCS, SOLIDITY, VYPER


@pytest.mark.parametrize(
    ("path", "pattern", "expected"),
    [
        ("src/Vault.sol", "**/*.sol", True),
        ("Vault.sol", "**/*.sol", True),
        ("src/Vault.SOL", "**/*.sol", True),
        ("src/Vault.sol:21", "**/*.sol", False),
        ("lib/forge-std/src/Test.sol", "lib/**", True),
        ("src/lib/Math.sol", "lib/**", False),
        ("src", "src/**", False),
        ("src/A.sol", "src/**", True),
        ("src/a/b/C.sol", "src/*.sol", False),
        ("test/Vault.t.sol", "**/test/**", True),
        ("contracts/Test1.sol", "**/[Tt]est?.sol", True),
    ],
)
def test_full_match(path, pattern, expected):
    assert full_match(path, pattern) is expected


_PATTERNS = ["**/*.sol", "**/test/**", "lib/**", "src/**", "src/*.sol", "**/README*", "**", "**/*"]
_PATHS = ["src/Vault.sol", "SRC/vault.sol", "test/Vault.t.sol", "lib/x/A.sol", "src", "README.md"]


@pytest.mark.skipif(sys.version_info < (3, 13), reason="PurePosixPath.full_match is 3.13+")
@pytest.mark.parametrize(("pattern", "path"), list(itertools.product(_PATTERNS, _PATHS)))
def test_full_match_answers_as_pathlib_does(pattern, path):
    expected = PurePosixPath(path).full_match(pattern, case_sensitive=False)

    assert full_match(path, pattern) is expected


# The platform's own cases (backend tests/test_agent_findings_language_profiles.py), for a
# Solidity contest with Vyper also defined.
@pytest.mark.parametrize(
    "path", ["src/Vault.sol", "src/Vault.SOL", "src/lib/Math.sol", "contracts/deep/Pool.sol"]
)
def test_a_solidity_source_file_is_accepted(path):
    assert is_source_file(path, [SOLIDITY])


@pytest.mark.parametrize(
    "path",
    [
        "test/Vault.t.sol",
        "script/Deploy.s.sol",
        "lib/forge-std/src/Test.sol",
        "src/Vault.vy",
        "README.md",
        "src/Makefile",
        "src/lib.rs",
        "src/Vault.sol:21",
        "src/mocks/MockToken.sol",
        "packages/a/node_modules/x/A.sol",
    ],
)
def test_a_file_outside_the_solidity_code_is_refused(path):
    assert not is_source_file(path, [SOLIDITY])


def test_each_language_of_a_contest_counts():
    assert is_source_file("contracts/Pool.vy", [SOLIDITY, VYPER])
    assert is_source_file("src/Vault.sol", [SOLIDITY, VYPER])


def test_the_first_matching_profile_decides():
    # Docs comes first here and matches, so the Solidity file in docs/ is documentation.
    assert not is_source_file("docs/Example.sol", [DOCS, SOLIDITY])
    assert is_source_file("docs/Example.sol", [SOLIDITY, DOCS])


def test_no_profile_accepts_nothing():
    assert not is_source_file("src/Vault.sol", [])
