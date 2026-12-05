"""Run one read-only SELECT for the visual tools."""

from __future__ import annotations

import logging
import os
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
    """A clickhouse-connect client with the MCP server's connection settings, and the same cap on the network timeout that mcp-clickhouse applies to its own queries."""
    import clickhouse_connect
    from mcp_clickhouse.mcp_env import get_config, get_mcp_config

    config = get_config().get_client_config()
    if "CLICKHOUSE_SEND_RECEIVE_TIMEOUT" not in os.environ:
        config["send_receive_timeout"] = min(config.get("send_receive_timeout", 300), get_mcp_config().query_timeout + 5)
    return clickhouse_connect.get_client(**config)


def limited(sql: str, max_rows: int) -> str:
    """Wrap a SELECT so ClickHouse returns at most max_rows + 1 rows (the extra row flags truncation)."""
    body = remove_sql_comments(sql).strip().rstrip(";").strip()
    if not body:
        raise ValueError("The query is empty.")
    return f"SELECT * FROM (\n{body}\n) LIMIT {max_rows + 1}"


def query_settings(client: Any) -> dict[str, str]:
    """mcp-clickhouse's own read-only setting plus its query timeout, both enforced by ClickHouse.

    The tool is read-only, so readonly is never below 1. The timeout is sent only when the user may
    change it: a profile with readonly = 1 forbids every setting, and then its own limits apply.
    """
    from mcp_clickhouse.clients import build_query_settings
    from mcp_clickhouse.mcp_env import get_mcp_config

    settings = build_query_settings(client)
    if settings.get("readonly") in (None, "0"):
        settings["readonly"] = "1"
    timeout = (getattr(client, "server_settings", None) or {}).get("max_execution_time")
    timeout_secs = get_mcp_config().query_timeout
    if getattr(timeout, "readonly", 0):
        logger.warning(
            "max_execution_time is read-only for this ClickHouse user; "
            "its profile limits apply instead of the %s s query timeout",
            timeout_secs,
        )
    else:
        settings["max_execution_time"] = str(timeout_secs)
    return settings


def run_select(sql: str, *, max_rows: int, client_factory: ClientFactory) -> QueryOutcome:
    client = client_factory()
    try:
        result = client.query(
            limited(sql, max_rows),
            settings=query_settings(client),
            transport_settings={"wait_end_of_query": "1"},
        )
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
