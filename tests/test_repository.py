"""Unpacking the platform's zipball and reading the files in scope."""

import zipfile

from agent.repository import read_files, unpack_repository


def _zipball(path, members: dict[str, str]) -> None:
    with zipfile.ZipFile(path, "w") as zipball:
        for name, content in members.items():
            zipball.writestr(name, content)


def test_github_top_folder_is_stripped(tmp_path):
    archive = tmp_path / "repo.zip"
    _zipball(archive, {"owner-repo-abc123/src/Vault.sol": "contract Vault {}"})

    root = unpack_repository(archive, tmp_path / "out")

    assert root.name == "owner-repo-abc123"
    assert (root / "src" / "Vault.sol").read_text() == "contract Vault {}"


def test_a_zip_without_one_top_folder_is_its_own_root(tmp_path):
    archive = tmp_path / "repo.zip"
    _zipball(archive, {"src/Vault.sol": "a", "README.md": "b"})

    root = unpack_repository(archive, tmp_path / "out")

    assert root == tmp_path / "out"


def test_scope_files_are_read_with_their_path_and_missing_ones_skipped(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "Vault.sol").write_text("contract Vault {}")
    (tmp_path.parent / "outside.sol").write_text("secret")

    content = read_files(tmp_path, ["src/Vault.sol", "src/Missing.sol", "../outside.sol"])

    assert content.files_read == 1
    assert content.text == "// src/Vault.sol\ncontract Vault {}\n\n"
