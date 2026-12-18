"""Idempotent Cypher DDL schema loader for GoSmart Graphite Agent."""

from __future__ import annotations

from pathlib import Path
from typing import List

from gosmart_graphite_agent.core.logging import get_logger
from gosmart_graphite_agent.db.neo4j import Neo4jClient

logger = get_logger("gosmart_agent.schema_loader")

_SCHEMA_DIR = Path(__file__).resolve().parent
_SCHEMA_FILES = ("agent_schema.cypher",)


class SchemaInitializationError(RuntimeError):
    """Raised when additive Neo4j schema DDL fails to execute."""


def _parse_cypher_statements(raw_text: str) -> List[str]:
    cleaned_lines = [line for line in raw_text.splitlines() if not line.strip().startswith("//")]
    joined = "\n".join(cleaned_lines)
    return [stmt.strip() for stmt in joined.split(";") if stmt.strip()]


async def apply_schema_async(client: Neo4jClient) -> int:
    """Apply additive AgentSession/AgentMessage Neo4j constraints and indexes idempotently."""
    executed = 0
    for filename in _SCHEMA_FILES:
        schema_path = _SCHEMA_DIR / filename
        if not schema_path.exists():
            continue
        statements = _parse_cypher_statements(schema_path.read_text(encoding="utf-8"))
        for statement in statements:
            try:
                await client.execute_query(statement)
                executed += 1
            except Exception as exc:
                logger.error("schema_statement_failed", file=filename, statement=statement, error=str(exc))
                raise SchemaInitializationError(f"Failed executing schema statement from {filename}: {exc}") from exc
    logger.info("agent_schema_applied", statements_executed=executed)
    return executed
