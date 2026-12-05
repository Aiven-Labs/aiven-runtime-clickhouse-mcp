"""Run one read-only SELECT for the visual tools."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Mapping

# Imported from clickhouse-connect's driver module because that is where it lives (pinned clickhouse-connect<2).
from clickhouse_connect.driver.query import remove_sql_comments

from .values import to_jsonable

logger = logging.getLogger("visual-tools")
ClientFactory = Callable[[], Any]


@dataclass(frozen=True)
class QueryStats:
    read_rows: int = 0
    read_bytes: int = 0
    elapsed_ns: int = 0

    @classmethod
    def from_summary(cls, summary: Mapping[str, Any] | None) -> QueryStats:
        values = summary or {}
        return cls(*(int(values.get(key) or 0) for key in ("read_rows", "read_bytes", "elapsed_ns")))

    def __add__(self, other: QueryStats) -> QueryStats:
        return QueryStats(
            self.read_rows + other.read_rows,
            self.read_bytes + other.read_bytes,
            self.elapsed_ns + other.elapsed_ns,
        )


@dataclass(frozen=True)
class QueryOutcome:
    columns: list[str]
    rows: list[dict[str, Any]]
    stats: QueryStats
    truncated: bool


def default_client() -> Any:
    """A clickhouse-connect client with exactly the MCP server's connection settings."""
    import clickhouse_connect
    from mcp_clickhouse.mcp_env import get_config

    return clickhouse_connect.get_client(**get_config().get_client_config())


def limited(sql: str, max_rows: int) -> str:
    """Wrap a SELECT so ClickHouse returns at most max_rows + 1 rows (the extra row flags truncation)."""
    body = remove_sql_comments(sql).strip().rstrip(";").strip()
    if not body:
        raise ValueError("The query is empty.")
    return f"SELECT * FROM (\n{body}\n) LIMIT {max_rows + 1}"


def run_select(sql: str, *, max_rows: int, client_factory: ClientFactory) -> QueryOutcome:
    client = client_factory()
    try:
        result = client.query(limited(sql, max_rows), transport_settings={"wait_end_of_query": "1"})
    finally:
        try:
            client.close()
        except Exception:
            logger.warning("Closing the ClickHouse client failed", exc_info=True)
    names = result.column_names
    # ClickHouse rejects different expressions that share an alias, so repeated names carry the same value.
    columns = list(dict.fromkeys(names))
    raw = result.result_rows
    rows = [{c: to_jsonable(v) for c, v in zip(names, row)} for row in raw[:max_rows]]
    return QueryOutcome(columns, rows, QueryStats.from_summary(result.summary), len(raw) > max_rows)
