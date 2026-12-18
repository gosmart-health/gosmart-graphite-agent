"""CLI entrypoint for GoSmart Graphite Agent (``gosmart-agent`` / ``gosmart-graphite-agent``)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from typing import Optional

from gosmart_graphite_agent import __version__
from gosmart_graphite_agent.actor.mcp_actor import shutdown_mcp_actor
from gosmart_graphite_agent.core.logging import setup_logging
from gosmart_graphite_agent.main import run
from gosmart_graphite_agent.service.mcp_registry_service import mcp_registry_service


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gosmart-agent",
        description="GoSmart.Health Graphite Agent CLI (defaults to starting the FastAPI server).",
    )
    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("serve", help="Start the FastAPI web server with uvicorn")
    subparsers.add_parser("check-mcp", help="Load ~/.gosmart-health/mcp + local MCP configs and probe live servers")
    subparsers.add_parser("version", help="Print package version")
    return parser


async def _run_check_mcp() -> int:
    setup_logging()
    try:
        snapshot = await mcp_registry_service.refresh_all()
        print(json.dumps(snapshot.model_dump(), indent=2))
        return 0
    finally:
        shutdown_mcp_actor()


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    command = args.command or "serve"

    if command == "version":
        print(f"gosmart-graphite-agent {__version__}")
        return 0

    if command == "check-mcp":
        return asyncio.run(_run_check_mcp())

    run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
