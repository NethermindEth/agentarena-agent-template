"""
Configuration management for the AI agent.
"""

from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    Application settings, read from the environment and from a `.env` file; a variable set in
    the environment wins over the file.
    """

    # Unknown keys are ignored, so a `.env` from the webhook template (WEBHOOK_AUTH_TOKEN) still
    # loads.
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Every command
    openai_api_key: str
    openai_model: str = "gpt-4.1-nano-2025-04-14"
    log_level: str = "INFO"
    log_file: str = "agent.log"

    # `poll` and `selftest`
    agentarena_api_key: str | None = None
    agentarena_api_url: str | None = None

    # `poll` only
    data_dir: str = "./data"
    # Comma-separated language profile slugs. Kept a string: pydantic-settings would read a list
    # as JSON.
    supported_language_profiles: str = "solidity"

    @property
    def api_base_url(self) -> str | None:
        """The platform's API base URL without a trailing slash, or None when it is not set."""
        if not self.agentarena_api_url:
            return None

        return self.agentarena_api_url.strip().rstrip("/") or None

    @property
    def supported_profiles(self) -> frozenset[str]:
        """The language profile slugs this agent audits, lower-cased."""
        slugs = (slug.strip().lower() for slug in self.supported_language_profiles.split(","))

        return frozenset(slug for slug in slugs if slug)


def load_config() -> Settings:
    """Load and return application configuration."""
    # Looks for `.env` from the package's folder upwards, so an editable install finds the
    # repository's `.env` from any folder. A variable already set in the environment wins.
    load_dotenv()

    return Settings()
