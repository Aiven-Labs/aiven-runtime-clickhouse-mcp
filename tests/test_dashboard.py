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
        assert re.search(r"sum(If)?\(trips", sql), name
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
    assert d.total_stats(d.run_dashboard(fake_run)) == QueryStats(4 * 63619, 4 * 636190, 4 * 3000000)


def test_weekday_numbers_become_names():
    rows = [{"weekday": 1, "trips": 3}, {"weekday": 7, "trips": 4}]
    assert d.with_weekday_names(rows) == [{"weekday": "Mon", "trips": 3}, {"weekday": "Sun", "trips": 4}]


def test_title_follows_the_loaded_months():
    results = d.run_dashboard(fake_run)
    assert d.title(results) == "NYC taxi trips, 2009-01 to 2010-12"
    results["by_month"] = outcome("by_month", [("2009-01", 14092413), ("2009-12", 14583404)])
    assert d.title(results) == "NYC taxi trips, 2009-01 to 2009-12"
    assert "NYC taxi trips, 2009-01 to 2009-12" in str(d.dashboard_view(results).to_json())


def test_dashboard_view_has_three_charts_headline_numbers_and_stats():
    types = node_types(d.dashboard_view(d.run_dashboard(fake_run)).to_json()["view"])
    assert types.count("BarChart") == 1
    assert types.count("LineChart") == 2
    assert types.count("Metric") == 4 + 3


def test_headline_numbers_are_formatted_and_bound():
    payload = d.dashboard_view(d.run_dashboard(fake_run)).to_json()
    state = payload["state"]["d"]
    assert (state["trips"], state["trips_per_day"], state["avg_fare"], state["avg_miles"]) == (
        "339.9M",
        "464,340",
        "$9.95",
        "2.7 mi",
    )
    assert "{{ d.avg_miles }}" in str(payload["view"])


def test_clickhouse_statistics_come_after_every_chart():
    view = str(d.dashboard_view(d.run_dashboard(fake_run)).to_json()["view"])
    last_chart = max(view.rindex(f"{{{{ d.{key} }}}}") for key in ("by_hour", "by_weekday"))
    assert view.index("{{ d.clickhouse }}") > last_chart
    assert view.index("{{ d.query_time }}") > last_chart


def ancestor_types(node, data: str, above: tuple[str, ...] = ()) -> tuple[str, ...] | None:
    """The component types above the chart bound to `data`, outermost first."""
    if isinstance(node, dict):
        if node.get("data") == data:
            return above
        children = above + ((node["type"],) if isinstance(node.get("type"), str) else ())
        nodes = node.values()
    elif isinstance(node, list):
        children, nodes = above, node
    else:
        return None
    for child in nodes:
        found = ancestor_types(child, data, children)
        if found is not None:
            return found
    return None


def test_time_of_day_chart_is_full_width():
    view = d.dashboard_view(d.run_dashboard(fake_run)).to_json()["view"]
    assert "Grid" not in ancestor_types(view, "{{ d.by_hour }}")
    assert "Grid" in ancestor_types(view, "{{ d.by_weekday }}")


def bound_rows(payload: dict, chart: dict) -> list[dict]:
    """The rows a chart's "{{ d.<key> }}" binding points at in the app's initial state."""
    key = re.fullmatch(r"\{\{ d\.(\w+) \}\}", chart["data"]).group(1)
    return payload["state"]["d"][key]


def test_every_chart_axis_and_series_is_a_key_of_its_bound_data():
    payload = d.dashboard_view(d.run_dashboard(fake_run)).to_json()
    found = charts(payload)
    assert len(found) == 3
    assert sorted(chart["xAxis"] for chart in found) == ["time", "time", "weekday"]
    for chart in found:
        keys = set(bound_rows(payload, chart)[0])
        assert chart["xAxis"] in keys
        assert {s["dataKey"] for s in chart["series"]} <= keys
    weekday = next(c for c in found if c["xAxis"] == "weekday")
    assert [row["weekday"] for row in bound_rows(payload, weekday)] == ["Mon", "Fri"]


def test_trip_length_chart_shares_the_hourly_rows_and_the_month_chart_is_gone():
    payload = d.dashboard_view(d.run_dashboard(fake_run)).to_json()
    miles = next(c for c in charts(payload) if {s["dataKey"] for s in c["series"]} == {"weekday_miles", "weekend_miles"})
    assert miles["data"] == "{{ d.by_hour }}"
    assert "{{ d.by_month }}" not in str(payload["view"])
    assert "by_month" not in payload["state"]["d"]


def test_raw_queries_leave_out_the_trips_the_rollup_leaves_out():
    from loader import nyc_taxi as nt

    assert d.CLEAN_TRIPS == nt.CLEAN_TRIPS
    for sql in d.queries(source="raw").values():
        assert d.CLEAN_TRIPS in sql
    for sql in d.queries(source="rollup").values():
        assert d.CLEAN_TRIPS not in sql  # already left out when the rollup was built


def test_hourly_query_averages_trip_length_for_weekdays_and_weekends():
    sql = d.queries()["by_hour"]
    assert "AS weekday_miles" in sql and "AS weekend_miles" in sql
    assert "sumIf(trip_distance, toDayOfWeek(day) <= 5)" in sql


def test_averages_are_na_when_no_trips_match():
    results = d.run_dashboard(fake_run)
    results["total"] = outcome("total", [(0, 0.0, None, None)])
    assert d.headline(results)["avg_fare"] == "n/a"
    assert d.headline(results)["avg_miles"] == "n/a"


def test_dashboard_text():
    text = d.dashboard_text(d.run_dashboard(fake_run))
    assert text.startswith("NYC taxi trips, 2009-01 to 2010-12: 339,897,217 trips from nyc_taxi.trips_hourly (materialized view).")
    assert "464,340 trips per day; average fare $9.95; average trip 2.7 mi." in text
    assert "Busiest time on weekdays: 7 PM (30,973 trips per day)." in text
    assert "Busiest time on weekends: 7 PM (25,562 trips per day)." in text
    assert "Busiest weekday: Fri (55,000,000 trips)." in text
    assert "Longest average trips on weekdays: 1 AM (4.4 mi)." in text
    assert "Longest average trips on weekends: 1 AM (4.3 mi)." in text


def test_dashboard_text_renders_missing_averages_as_na():
    results = d.run_dashboard(fake_run)
    results["total"] = outcome("total", [(0, 0.0, None, None)])
    text = d.dashboard_text(results)
    assert "average fare n/a; average trip n/a" in text
    assert "None" not in text


def test_dashboard_text_survives_empty_groups():
    results = d.run_dashboard(fake_run)
    for name in ("by_hour", "by_month", "by_weekday"):
        results[name] = outcome(name, [])
    text = d.dashboard_text(results)
    assert text.startswith("NYC taxi trips: 339,897,217 trips from")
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


def test_filters_that_match_nothing_say_so_instead_of_blaming_the_load():
    def run(sql: str) -> QueryOutcome:
        return outcome("total", [(0,)])

    with pytest.raises(ValueError, match=r"No trips match these filters \(dispute trips, weekends only\)"):
        d.run_dashboard(run, d.Filters(payment="dispute", days="weekends"))


def test_every_query_keeps_to_the_loaded_years_so_sources_and_views_agree():
    assert d.queries() == d.QUERIES
    for source in d.SOURCES:
        for name, sql in d.queries(source=source).items():
            assert "IN (2009, 2010)" in sql, (source, name)
    assert d.QUERIES["by_hour"].endswith("WHERE toYear(day) IN (2009, 2010) GROUP BY hour ORDER BY hour")


@pytest.mark.parametrize("hour,label", [(0, "12 AM"), (1, "1 AM"), (11, "11 AM"), (12, "12 PM"), (13, "1 PM"), (23, "11 PM")])
def test_clock_labels(hour, label):
    assert d.clock(hour) == label


def test_time_of_day_chart_has_a_line_for_weekdays_and_weekends():
    payload = d.dashboard_view(d.run_dashboard(fake_run)).to_json()
    chart = next(c for c in charts(payload) if c["xAxis"] == "time")
    assert [s["dataKey"] for s in chart["series"]] == ["weekdays", "weekends"]
    assert [row["time"] for row in bound_rows(payload, chart)] == ["1 AM", "7 PM"]


def test_terminal_draws_weekdays_and_weekends_on_one_scale():
    text = d.dashboard_terminal(d.run_dashboard(fake_run))
    lines = text.splitlines()
    weekday_1am = next(l for l in lines[lines.index("Weekdays:"):] if l.startswith("1 AM"))
    weekend_7pm = next(l for l in lines[lines.index("Weekends:"):] if l.startswith("7 PM"))
    # 9,045 against the shared top of 30,973 is about 9 blocks of 30; 25,562 is about 25.
    assert weekday_1am.count("█") == round(30 * 9045 / 30973)
    assert weekend_7pm.count("█") == round(30 * 25562 / 30973)


def test_a_days_filter_leaves_one_line():
    results = d.run_dashboard(fake_run)
    results["by_hour"] = outcome("by_hour", [(1, None, 25275.0), (19, None, 25562.0)])
    text = d.dashboard_terminal(results, d.Filters(days="weekends"))
    assert "Weekends:" in text and "Weekdays:" not in text
    assert "Busiest time on weekdays" not in d.dashboard_text(results)


def test_raw_source_asks_the_same_questions_of_the_raw_table():
    raw = d.queries(d.Filters(start="2010-06", days="weekends"), "raw")
    assert set(raw) == set(d.QUERIES)
    for name, sql in raw.items():
        assert "FROM nyc_taxi.trips " in sql or sql.endswith("FROM nyc_taxi.trips"), name
        assert "trips_hourly" not in sql and "sum(trips)" not in sql and "sumIf(trips" not in sql, name
        assert "toDate(pickup_datetime) >= toDate('2010-06-01')" in sql, name
        assert "toDayOfWeek(toDate(pickup_datetime)) >= 6" in sql, name


def test_unknown_source_is_rejected():
    with pytest.raises(ValueError, match="source must be one of rollup, raw"):
        d.run_dashboard(fake_run, source="cache")


def test_summary_names_the_table_read():
    results = d.run_dashboard(fake_run)
    assert d.dashboard_state(results, source="raw")["summary"] == "339,897,217 trips from nyc_taxi.trips (raw table)."
    assert d.dashboard_state(results)["summary"] == "339,897,217 trips from nyc_taxi.trips_hourly (materialized view)."


def test_app_shows_a_loading_indicator_while_it_queries():
    payload = d.dashboard_view(d.run_dashboard(fake_run), source="raw")
    app = payload.to_json()
    assert app["state"]["source"] == "raw" and app["state"]["loading"] is False
    view = str(app["view"])
    assert "Querying ClickHouse" in view and "'loading'" in view


def test_the_full_loaded_range_counts_as_no_filter():
    assert d.within_loaded_years(d.Filters(start="2009-01", end="2010-12")) == d.Filters()
    assert d.within_loaded_years(d.Filters(start="2009-01", end="2010-06")) == d.Filters(end="2010-06")


def test_model_summary_explains_the_date_range():
    assert "covers 2009-01 to 2010-12" in d.dashboard_text(d.run_dashboard(fake_run))


def test_terminal_shows_what_clickhouse_did_as_a_table():
    text = d.dashboard_terminal(d.run_dashboard(fake_run))
    assert "## What ClickHouse did (4 queries combined)" in text
    assert text.rstrip().endswith("| Query time | 12 ms |")  # last thing in the layout
    assert "|  | Materialized view |\n| --- | ---: |\n| Rows read | 254,476 |" in text


def test_terminal_also_explains_the_date_range():
    assert d.DATE_RANGE_NOTE in d.dashboard_terminal(d.run_dashboard(fake_run))


def test_statistics_table_has_a_row_per_metric_and_a_column_per_source():
    lines = d.stats_table(d.QueryStats(254452, 3690000, 29000000), "rollup").splitlines()
    assert lines[0] == "|  | Materialized view |"
    assert lines[1] == "| --- | ---: |"
    assert lines[2:] == ["| Rows read | 254,452 |", "| Data read | 3.52 MiB |", "| Query time | 29 ms |"]
    assert "|  | Raw table |" in d.stats_table(d.QueryStats(1, 1, 1), "raw")
