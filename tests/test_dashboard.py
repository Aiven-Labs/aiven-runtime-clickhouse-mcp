import re

import pytest

from tests.fakes import DASHBOARD_ROWS, FakeClient, FakeResult, node_types
from visual_tools import dashboard as d
from visual_tools.runner import QueryOutcome, QueryStats

STATS = QueryStats(63619, 636190, 3000000)


def outcome(name: str, rows: list[tuple] | None = None) -> QueryOutcome:
    cols, canned = DASHBOARD_ROWS[name]
    return QueryOutcome(list(cols), [dict(zip(cols, r)) for r in (canned if rows is None else rows)], STATS, False)


def fake_run(sql: str) -> QueryOutcome:
    return outcome(next(k for k, q in d.QUERIES.items() if q == sql))


def charts(payload: dict) -> list[dict]:
    found: list[dict] = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") in ("BarChart", "LineChart"):
                found.append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(payload)
    return found


def test_every_query_reads_the_rollup_with_summing_semantics():
    for name, sql in d.QUERIES.items():
        assert d.ROLLUP in sql, name
        assert "sum(trips)" in sql, name
        assert "count(" not in sql and "avg(" not in sql, name
        assert re.search(r"nyc_taxi\.trips\b(?!_hourly)", sql) is None, name


def test_run_dashboard_runs_total_first_then_each_query_once():
    seen: list[str] = []

    def run(sql: str) -> QueryOutcome:
        seen.append(sql)
        return fake_run(sql)

    d.run_dashboard(run)
    assert seen[0] == d.QUERIES["total"]
    assert sorted(seen) == sorted(d.QUERIES.values())


def test_empty_rollup_fails_fast_with_a_clear_message():
    seen: list[str] = []

    def run(sql: str) -> QueryOutcome:
        seen.append(sql)
        return outcome("total", [(0,)])

    with pytest.raises(ValueError, match="nyc_taxi.trips_hourly is empty. Load data with"):
        d.run_dashboard(run)
    assert seen == [d.QUERIES["total"]]


def test_total_stats_sums_all_queries():
    assert d.total_stats(d.run_dashboard(fake_run)) == QueryStats(5 * 63619, 5 * 636190, 5 * 3000000)


def test_weekday_numbers_become_names():
    rows = [{"weekday": 1, "trips": 3}, {"weekday": 7, "trips": 4}]
    assert d.with_weekday_names(rows) == [{"weekday": "Mon", "trips": 3}, {"weekday": "Sun", "trips": 4}]


def test_title_follows_the_loaded_months():
    results = d.run_dashboard(fake_run)
    assert d.title(results) == "NYC taxi trips, 2009-01 to 2010-12"
    results["by_month"] = outcome("by_month", [("2009-01-01", 14092413), ("2009-12-01", 14583404)])
    assert d.title(results) == "NYC taxi trips, 2009-01 to 2009-12"
    assert "NYC taxi trips, 2009-01 to 2009-12" in str(d.dashboard_view(results).to_json())


def test_dashboard_view_has_four_charts_and_stats():
    types = node_types(d.dashboard_view(d.run_dashboard(fake_run)).to_json()["view"])
    assert types.count("BarChart") == 3
    assert types.count("LineChart") == 1
    assert types.count("Metric") == 3


def test_every_chart_axis_and_series_is_a_key_of_its_data():
    found = charts(d.dashboard_view(d.run_dashboard(fake_run)).to_json())
    assert len(found) == 4
    assert sorted(chart["xAxis"] for chart in found) == ["hour", "month", "payment_type", "weekday"]
    for chart in found:
        keys = set(chart["data"][0])
        assert chart["xAxis"] in keys
        assert {s["dataKey"] for s in chart["series"]} <= keys
    weekday = next(c for c in found if c["xAxis"] == "weekday")
    assert [row["weekday"] for row in weekday["data"]] == ["Mon", "Fri"]


def test_tip_chart_label_carries_the_cash_caveat():
    view = d.dashboard_view(d.run_dashboard(fake_run)).to_json()
    assert "Tips as % of fares, by payment type (card tips only; cash tips are not recorded)" in str(view)


def test_dashboard_text():
    text = d.dashboard_text(d.run_dashboard(fake_run))
    assert text.startswith("NYC taxi trips, 2009-01 to 2010-12: 339,897,217 trips.")
    assert "from nyc_taxi.trips_hourly, the rollup a materialized view keeps up to date" in text
    assert "credit 18.7%" in text
    assert "(cash tips are not recorded)." in text
    assert "Busiest hour: 19 (21,000,000 trips)." in text
    assert "Busiest weekday: Fri (55,000,000 trips)." in text


def test_dashboard_text_renders_a_missing_tip_pct_as_na():
    results = d.run_dashboard(fake_run)
    results["tip_by_payment"] = outcome("tip_by_payment", [("cash", 232462439, None), ("credit", 106508576, 18.7)])
    text = d.dashboard_text(results)
    assert "cash n/a" in text
    assert "None" not in text
    assert "credit 18.7%" in text


def test_dashboard_text_survives_empty_groups():
    results = d.run_dashboard(fake_run)
    for name in ("by_hour", "tip_by_payment", "by_month", "by_weekday"):
        results[name] = outcome(name, [])
    text = d.dashboard_text(results)
    assert text.startswith("NYC taxi trips: 339,897,217 trips.")
    assert "Busiest" not in text


def test_table_exists_checks_the_rollup_and_closes_the_client():
    clients: list[FakeClient] = []

    def factory(value: int):
        def make() -> FakeClient:
            clients.append(FakeClient(lambda sql: FakeResult(("c",), [(value,)])))
            return clients[-1]

        return make

    assert d.table_exists(factory(1)) is True
    assert d.table_exists(factory(0)) is False
    assert all(c.closed for c in clients)
    assert clients[0].queries == [d.TABLE_EXISTS_SQL]
    assert "'trips_hourly'" in d.TABLE_EXISTS_SQL


def test_table_exists_survives_a_failing_close(caplog):
    class FailingClose(FakeClient):
        def close(self):
            raise OSError("socket already closed")

    client = FailingClose(lambda sql: FakeResult(("c",), [(1,)]))
    assert d.table_exists(lambda: client) is True
    assert "Closing the ClickHouse client failed" in caplog.text
