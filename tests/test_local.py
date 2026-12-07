"""Local mode: the files reach the prompt as poll mode sends them, and severities are the four."""

import json

from agent import local
from agent.config import Settings
from agent.services.auditor import Audit, VulnerabilityFinding


class _Auditor:
    """Stands in for `SolidityAuditor`, keeping the contracts it was given."""

    contracts: list[str] = []

    def __init__(self, api_key: str, model: str):
        pass

    def audit_files(self, contracts: str) -> Audit:
        _Auditor.contracts.append(contracts)
        finding = VulnerabilityFinding(title="F", description="D", severity="Critical")

        return Audit(findings=[finding])


def test_local_mode_formats_files_and_normalises_severities(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "Vault.sol").write_text("contract Vault {}")
    monkeypatch.setattr(local, "clone_repository", lambda url, commit: str(repo))
    monkeypatch.setattr(local, "SolidityAuditor", _Auditor)
    output = tmp_path / "audit.json"

    local.process_local(
        "https://github.com/owner/repo",
        str(output),
        Settings(_env_file=None, openai_api_key="unused"),
    )

    assert _Auditor.contracts == ["// src/Vault.sol\ncontract Vault {}\n\n"]
    assert [finding["severity"] for finding in json.loads(output.read_text())] == ["High"]
