"""Test doubles for clickhouse-connect clients, plus helpers for Prefab payloads."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

DEFAULT_SUMMARY = {"read_rows": "339897217", "read_bytes": "1359588868", "elapsed_ns": "1286635861"}

# Canned rows for each dashboard query, keyed like visual_tools.dashboard.QUERIES.
DASHBOARD_ROWS: dict[str, tuple[tuple[str, ...], list[tuple]]] = {
    "total": (("total_trips", "trips_per_day", "avg_fare", "avg_miles"), [(339897217, 464340.0, 9.95, 2.71)]),
    "by_hour": (
        ("hour", "weekdays", "weekends", "weekday_miles", "weekend_miles"),
        [(1, 9045.0, 25275.0, 4.36, 4.28), (19, 30973.0, 25562.0, 2.43, 2.56)],
    ),
    "by_month": (("month", "trips"), [("2009-01", 14092413), ("2010-12", 13819322)]),
    "by_weekday": (("weekday", "trips"), [(1, 42911295), (5, 55000000)]),
}
LOADED_MONTHS = ["2009-01", "2009-02", "2010-12"]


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
    from visual_tools.dashboard import MONTHS_SQL, SOURCES, TABLE_EXISTS_SQL, queries
    from visual_tools.runner import limited

    default_rows = rows if rows is not None else [(0, 13437340), (1, 9978646)]
    # Dashboard queries are recognised by what they select, so filtered versions match too.
    selects = [(name, query.split(" FROM ")[0]) for source in SOURCES for name, query in queries(source=source).items()]
    seen: list[str] = []

    def respond(sql: str) -> FakeResult:
        if sql == TABLE_EXISTS_SQL:
            return FakeResult(("c",), [(1 if table_present else 0,)])
        if fail_queries:
            raise RuntimeError("Code: 47. DB::Exception: Unknown identifier 'nope'")
        seen.append(sql)
        if sql == limited(MONTHS_SQL, MAX_ROWS):
            return FakeResult(("month",), [(m,) for m in LOADED_MONTHS])
        inner = sql.removeprefix("SELECT * FROM (\n").rsplit("\n) LIMIT ", 1)[0]  # undo runner.limited()
        for name, select in selects:
            if inner.startswith(select + " FROM "):
                cols, canned = DASHBOARD_ROWS[name]
                if empty_rollup and name == "total":
                    return FakeResult(cols, [(0, 0.0, None, None)])
                return FakeResult(cols, canned)
        return FakeResult(columns, default_rows)

    factory = lambda: FakeClient(respond)  # noqa: E731
    factory.seen = seen  # every SQL statement sent, for tests that check the filters reached ClickHouse
    return factory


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
