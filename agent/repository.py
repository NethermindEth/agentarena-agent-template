"""
The task's repository on disk: unpacking the platform's zipball and reading the files in scope.
"""

import logging
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScopeContent:
    """The files read for the prompt, each after a `// path` line, and how many were found."""

    text: str
    files_read: int


def unpack_repository(archive: Path, destination: Path) -> Path:
    """
    Extract the zip at `archive` into `destination` and return the repository's root. GitHub's
    zipball holds one top folder (`owner-repo-sha/`); task paths are relative to what is inside
    it, so that folder is the root.
    """
    # zipfile drops absolute paths and `..` from member names, so nothing lands outside.
    with zipfile.ZipFile(archive) as zipball:
        zipball.extractall(destination)

    entries = list(destination.iterdir())
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]

    return destination


def read_files(repo_root: Path, paths: Sequence[str], text_only: bool = False) -> ScopeContent:
    """
    The files at `paths`, repo-relative, each after a `// path` line, as the audit prompt takes
    them. A file that is missing, or outside the repository, is logged and skipped. A file that
    is not UTF-8 is read as Latin-1, or with `text_only` skipped: a sponsor's documentation may
    be a PDF or an image, which would fill the prompt with noise.
    """
    root = repo_root.resolve()
    sections: list[str] = []
    for path in paths:
        full_path = (root / path).resolve()
        if not full_path.is_relative_to(root) or not full_path.is_file():
            logger.warning(f"File in scope not found in the repository: {path}")
            continue

        try:
            content = full_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            if text_only:
                logger.warning(f"Skipping {path}: not a UTF-8 text file")
                continue
            content = full_path.read_text(encoding="latin-1")
        sections.append(prompt_section(path, content))

    return ScopeContent(text="".join(sections), files_read=len(sections))


def prompt_section(path: str, content: str) -> str:
    """
    One file as the audit prompt takes it: a `// path` line, then its content. The prompt tells
    the model to name files by these paths.
    """
    return f"// {path}\n{content}\n\n"
