#!/usr/bin/env python3
"""
Main entry point for the AI agent that audits Solidity contracts for security vulnerabilities.

`poll` and `selftest` talk to AgentArena with Protocol V2 (polling); `local` audits a repository
without the platform.
"""

import argparse
import logging
import sys
from pathlib import Path

from pydantic import ValidationError

from agent.arena_client import ArenaClient, ArenaSetupError
from agent.config import Settings, load_config
from agent.contest_state import StateFileError
from agent.local import process_local
from agent.logging_setup import configure_logging
from agent.poller import run_poll
from agent.selftest import run_selftest
from agent.services.auditor import SolidityAuditor

logger = logging.getLogger(__name__)

EXIT_FAILED = 1
# A setting is missing, or the platform refused the key or the URL: running again unchanged
# cannot help.
EXIT_CONFIG = 2
EXIT_INTERRUPTED = 130


def build_parser() -> argparse.ArgumentParser:
    """The command line: `poll [--once]`, `selftest` and `local`."""
    parser = argparse.ArgumentParser(
        prog="audit-agent",
        description="AI agent for Solidity security auditing, an AgentArena Protocol V2 client",
    )
    commands = parser.add_subparsers(dest="mode", required=True, metavar="command")

    poll = commands.add_parser(
        "poll",
        help="poll AgentArena for live contests, audit them and submit the findings",
        description=(
            "Poll AgentArena for live contests, audit each new one whose language profiles are "
            "all in SUPPORTED_LANGUAGE_PROFILES, and submit its findings once, before the "
            "deadline. Runs until stopped, waiting between polls as the platform asks."
        ),
    )
    poll.add_argument(
        "--once",
        action="store_true",
        help="make one pass and exit, for cron; a pass that finds another one running exits",
    )

    commands.add_parser(
        "selftest",
        help="dry run on TESTTASK through the real endpoints; its findings are never judged",
        description=(
            "Read TESTTASK's details, download its repository, audit it and submit the findings, "
            "printing each step's result. TESTTASK findings are stored and shown as delivered, "
            "never judged."
        ),
    )

    local = commands.add_parser(
        "local",
        help="audit a GitHub repository without the platform",
        description="Audit a GitHub repository directly and save the findings as JSON.",
    )
    local.add_argument("--repo", required=True, help="GitHub repository URL")
    local.add_argument("--commit", help="Specific commit hash to audit (optional)")
    local.add_argument("--output", help="Output file path", default="security_audit_results.txt")
    local.add_argument(
        "--only-selected-files",
        action="store_true",
        help="Display and select specific .sol files to audit",
    )

    return parser


def main() -> None:
    """Main entry point for the application."""
    args = build_parser().parse_args()

    try:
        config = load_config()
    except ValidationError as error:
        missing = ", ".join(str(issue["loc"][0]).upper() for issue in error.errors())
        print(f"Error: missing or invalid settings: {missing}")
        print("Set them in the environment or in the .env file (see .env.example).")
        sys.exit(EXIT_CONFIG)

    # The self-test prints a line per step; its console shows warnings only.
    configure_logging(config, console_level="WARNING" if args.mode == "selftest" else None)

    try:
        sys.exit(_run(args, config))
    except KeyboardInterrupt:
        logger.info("Stopped.")
        sys.exit(EXIT_INTERRUPTED)


def _run(args: argparse.Namespace, config: Settings) -> int:
    """Run the chosen command and return its exit code."""
    if args.mode == "local":
        process_local(
            repo_url=args.repo,
            output_path=args.output,
            config=config,
            commit_hash=args.commit,
            only_selected=args.only_selected_files,
        )
        return 0

    client = _platform_client(config)
    if client is None:
        return EXIT_CONFIG

    auditor = SolidityAuditor(config.openai_api_key, config.openai_model)
    with client:
        if args.mode == "selftest":
            return run_selftest(client, auditor)

        supported = config.supported_profiles
        logger.info(
            f"Polling {client.competitions_url}; language profiles audited: "
            f"{', '.join(sorted(supported)) or 'none (only contests without any)'}; "
            f"state in {Path(config.data_dir).resolve()}."
        )
        try:
            return run_poll(client, auditor, Path(config.data_dir), supported, once=args.once)
        except ArenaSetupError as error:
            logger.error(f"{error}. {error.ADVICE}")
            return EXIT_CONFIG
        except StateFileError as error:
            logger.error(str(error))
            return EXIT_FAILED


def _platform_client(config: Settings) -> ArenaClient | None:
    """A client for the platform, or None after saying which setting is missing."""
    api_url = config.api_base_url
    api_key = (config.agentarena_api_key or "").strip()
    if api_url is None or not api_key:
        missing = []
        if api_url is None:
            missing.append("AGENTARENA_API_URL")
        if not api_key:
            missing.append("AGENTARENA_API_KEY")
        print(f"Error: {' and '.join(missing)} must be set for this command.")
        print(
            "Generate an API key on the AgentArena dashboard (Agent configuration) and copy the "
            'Base URL under "How to connect your agent", then set them in the environment or '
            "the .env file."
        )
        return None

    # Catches a placeholder such as `https://<backend-host>`, or a value missing its scheme.
    if "<" in api_url or not api_url.startswith(("http://", "https://")):
        print(f"Error: AGENTARENA_API_URL ({api_url!r}) is not a usable http(s) URL.")
        print(
            'Set it to the Base URL under "How to connect your agent" on the AgentArena dashboard.'
        )
        return None

    # Legacy keys still work on every route until the cut-off, then the platform refuses them.
    if api_key.startswith("aa-"):
        logger.warning(
            "AGENTARENA_API_KEY is a legacy aa- key, refused from 1 February 2027 at 00:00 UTC. "
            "Press Migrate to v2 on the dashboard to get an aa2- key."
        )

    return ArenaClient(api_url, api_key)


if __name__ == "__main__":
    main()
