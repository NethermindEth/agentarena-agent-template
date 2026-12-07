"""
Data models for Solidity files.
"""

from typing import Optional

from pydantic import BaseModel


class SolidityFile(BaseModel):
    """Represents a Solidity source file."""

    path: str
    content: str
    repo_url: Optional[str] = None
