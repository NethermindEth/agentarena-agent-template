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


# The start of a PDF, whose binary streams are not UTF-8.
_PDF = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<< /Length 4 >>\nstream\n\x89\xff\x00\x10\nendstream"


def test_a_file_that_is_not_utf8_is_read_as_latin1(tmp_path):
    (tmp_path / "Vault.sol").write_bytes("// café\ncontract Vault {}".encode("latin-1"))

    content = read_files(tmp_path, ["Vault.sol"])

    assert content.files_read == 1
    assert "café" in content.text


def test_documentation_that_is_not_text_is_skipped(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "whitepaper.pdf").write_bytes(_PDF)
    (tmp_path / "docs" / "overview.md").write_text("# Overview\n")

    content = read_files(tmp_path, ["docs/whitepaper.pdf", "docs/overview.md"], text_only=True)

    assert content.files_read == 1
    assert "// docs/overview.md" in content.text
    assert "whitepaper" not in content.text
