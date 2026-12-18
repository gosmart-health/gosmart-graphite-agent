"""Package metadata and CLI sanity tests."""

from __future__ import annotations

import gosmart_graphite_agent
from gosmart_graphite_agent.__main__ import main


def test_package_version() -> None:
    assert gosmart_graphite_agent.__version__ == "0.1.0"


def test_cli_version_subcommand(capsys) -> None:
    code = main(["version"])
    captured = capsys.readouterr()
    assert code == 0
    assert "gosmart-graphite-agent 0.1.0" in captured.out
