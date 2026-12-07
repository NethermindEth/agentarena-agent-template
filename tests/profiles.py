"""Language profiles as the platform defines them, for the tests."""

from agent.types import LanguageProfile

# Solidity as the platform's development seed stores it (backend services/language_profiles.py).
SOLIDITY = LanguageProfile(
    slug="solidity",
    name="Solidity",
    source_patterns=["**/*.sol"],
    excluded_patterns=[
        "**/test/**",
        "**/tests/**",
        "**/script/**",
        "**/scripts/**",
        "**/mocks/**",
        "**/*.t.sol",
        "**/*.s.sol",
        "lib/**",
        "**/node_modules/**",
    ],
)
VYPER = LanguageProfile(slug="vyper", name="Vyper", source_patterns=["**/*.vy"])
DOCS = LanguageProfile(slug="docs", name="Documentation", source_patterns=["**/*.md", "**/docs/**"])
