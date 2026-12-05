"""Test doubles for clickhouse-connect clients, plus helpers for Prefab payloads."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

DEFAULT_SUMMARY = {"read_rows": "339897217", "read_bytes": "1359588868", "elapsed_ns": "1286635861"}

# Canned rows for each dashboard query, keyed like visual_tools.dashboard.QUERIES.
DASHBOARD_ROWS: dict[str, tuple[tuple[str, ...], list[tuple]]] = {
    "total": (("trips",), [(339897217,)]),
    "by_hour": (("hour", "trips"), [(0, 13437340), (19, 21000000)]),
    "tip_by_payment": (
        ("payment_type", "trips", "tip_pct"),
        [("cash", 232462439, 0.0), ("credit", 106508576, 18.7)],
    ),
    "by_month": (("month", "trips"), [("2009-01-01", 14092413), ("2010-12-01", 13819322)]),
    "by_weekday": (("weekday", "trips"), [(1, 42911295), (5, 55000000)]),
}


@dataclass
class FakeResult:
    column_names: tuple[str, ...] = ()
    result_rows: list[tuple] = field(default_factory=list)
    summary: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_SUMMARY))
    written_rows: int = 0


class FakeClient:
    """Records SQL and answers through responder(sql)."""

    def __init__(
        self,
        responder: Callable[[str], FakeResult] | None = None,
        server_settings: dict | None = None,
    ):
        self.responder = responder or (lambda sql: FakeResult())
        self.queries: list[str] = []
        self.transport_settings: list[dict | None] = []
        self.settings: list[dict | None] = []
        self.server_settings = server_settings or {}
        self.commands: list[str] = []
        self.inserts: list[dict[str, Any]] = []
        self.closed = False

    def query(self, sql: str, settings: dict | None = None, transport_settings: dict | None = None) -> FakeResult:
        self.queries.append(sql)
        self.settings.append(settings)
        self.transport_settings.append(transport_settings)
        return self.responder(sql)

    def command(self, sql: str) -> FakeResult:
        self.commands.append(sql)
        return self.responder(sql)

    def insert(self, table, data, column_names=None, database=None) -> None:
        self.inserts.append({"table": table, "data": data, "column_names": column_names, "database": database})

    def close(self) -> None:
        self.closed = True


def fake_clickhouse(
    table_present: bool = True,
    columns: tuple[str, ...] = ("hour", "trips"),
    rows: list[tuple] | None = None,
    fail_queries: bool = False,
    empty_rollup: bool = False,
) -> Callable[[], FakeClient]:
    """A client factory that answers the table check, the dashboard queries, and any other SELECT."""
    from visual_tools import MAX_ROWS
    from visual_tools.dashboard import QUERIES, TABLE_EXISTS_SQL
    from visual_tools.runner import limited

    default_rows = rows if rows is not None else [(0, 13437340), (1, 9978646)]

    def respond(sql: str) -> FakeResult:
        if sql == TABLE_EXISTS_SQL:
            return FakeResult(("c",), [(1 if table_present else 0,)])
        if fail_queries:
            raise RuntimeError("Code: 47. DB::Exception: Unknown identifier 'nope'")
        for name, query in QUERIES.items():
            if sql == limited(query, MAX_ROWS):
                cols, canned = DASHBOARD_ROWS[name]
                if empty_rollup and name == "total":
                    return FakeResult(("trips",), [(0,)])
                return FakeResult(cols, canned)
        return FakeResult(columns, default_rows)

    return lambda: FakeClient(respond)


def node_types(node: Any) -> list[str]:
    """Every component "type" in a Prefab JSON payload, depth first."""
    found: list[str] = []
    if isinstance(node, dict):
        if isinstance(node.get("type"), str):
            found.append(node["type"])
        for value in node.values():
            found += node_types(value)
    elif isinstance(node, list):
        for value in node:
            found += node_types(value)
    return found
