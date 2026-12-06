import json

import pytest

from tests.fakes import node_types
from visual_tools.render import (
    TERMINAL_BAR_ROWS,
    ChartSpec,
    check_columns,
    check_shape,
    query_terminal,
    query_text,
    query_view,
)
from visual_tools.runner import QueryOutcome, QueryStats

ROWS = [{"hour": 0, "trips": 13437340}, {"hour": 1, "trips": 9978646}]
OUT = QueryOutcome(["hour", "trips"], ROWS, QueryStats(339897217, 1359588868, 1286635861), False)
CHARTS = {"BarChart", "LineChart", "AreaChart", "PieChart"}


@pytest.mark.parametrize(
    "spec,message",
    [
        (ChartSpec(chart="radar"), "chart must be one of"),
        (ChartSpec(chart="bar", y=("trips",)), "needs x"),
        (ChartSpec(chart="line", x="hour"), "needs y"),
        (ChartSpec(chart="pie", x="hour", y=("a", "b")), "exactly one y"),
    ],
)
def test_check_shape_rejects_bad_specs(spec, message):
    with pytest.raises(ValueError, match=message):
        check_shape(spec)


def test_check_shape_accepts_table_without_axes():
    check_shape(ChartSpec(chart="table"))


def test_check_columns_lists_available_columns():
    with pytest.raises(ValueError, match=r"Unknown column\(s\): fare\. Available columns: hour, trips\."):
        check_columns(ChartSpec(chart="bar", x="hour", y=("fare",)), OUT)


@pytest.mark.parametrize("chart,expected", [("bar", "BarChart"), ("line", "LineChart"), ("area", "AreaChart"), ("pie", "PieChart")])
def test_query_view_has_chart_table_stats_and_title(chart, expected):
    spec = ChartSpec(chart=chart, x="hour", y=("trips",), title="Trips by hour")
    types = node_types(query_view(spec, OUT).to_json()["view"])
    assert expected in types
    assert "DataTable" in types
    assert types.count("Metric") == 3
    assert "Heading" in types


def test_table_view_has_no_chart():
    types = node_types(query_view(ChartSpec(chart="table"), OUT).to_json()["view"])
    assert not CHARTS & set(types)
    assert "DataTable" in types


def test_truncated_view_says_so():
    out = QueryOutcome(OUT.columns, ROWS, OUT.stats, True)
    payload = json.dumps(query_view(ChartSpec(chart="table"), out).to_json())
    assert "Showing the first 2 rows." in payload


def test_query_text_has_stats_columns_and_preview():
    text = query_text(OUT)
    assert text.startswith("2 rows returned. ClickHouse read 339,897,217 rows (1.27 GiB) in 1.29 s.")
    assert "Columns: hour, trips" in text
    assert '{"hour": 0, "trips": 13437340}' in text


def find(node, kind):
    if isinstance(node, dict):
        if node.get("type") == kind:
            return node
        for v in node.values():
            if (hit := find(v, kind)) is not None:
                return hit
    elif isinstance(node, list):
        for v in node:
            if (hit := find(v, kind)) is not None:
                return hit
    return None


def view_json(spec, out=OUT):
    return query_view(spec, out).to_json()["view"]


@pytest.mark.parametrize("chart,kind", [("bar", "BarChart"), ("line", "LineChart"), ("area", "AreaChart")])
def test_axis_charts_use_positional_keys(chart, kind):
    view = view_json(ChartSpec(chart=chart, x="hour", y=("trips",)))
    node = find(view, kind)
    assert node["xAxis"] == "c0"
    assert node["series"][0]["dataKey"] == "c1"
    assert node["series"][0]["label"] == "trips"
    table = find(view, "DataTable")
    assert [(c["key"], c["header"]) for c in table["columns"]] == [("c0", "hour"), ("c1", "trips")]
    assert table["rows"] == [{"c0": 0, "c1": 13437340}, {"c0": 1, "c1": 9978646}]


def test_pie_uses_positional_keys():
    node = find(view_json(ChartSpec(chart="pie", x="hour", y=("trips",))), "PieChart")
    assert node["dataKey"] == "c1"
    assert node["nameKey"] == "c0"


def test_dotted_column_name_gets_safe_key():
    out = QueryOutcome(
        ["payment_type", "quantile(0.5)(fare_amount)"],
        [{"payment_type": "cash", "quantile(0.5)(fare_amount)": 8.5}],
        OUT.stats,
        False,
    )
    table = find(view_json(ChartSpec(chart="table"), out), "DataTable")
    assert table["columns"][1]["key"] == "c1"
    assert table["columns"][1]["header"] == "quantile(0.5)(fare_amount)"
    assert table["rows"] == [{"c0": "cash", "c1": 8.5}]


def test_chart_data_is_numeric_but_table_keeps_values():
    rows = [
        {"k": "a", "v": "9007199254740993"},
        {"k": "b", "v": 5},
        {"k": "c", "v": "NaN"},
    ]
    out = QueryOutcome(["k", "v"], rows, OUT.stats, False)
    app = query_view(ChartSpec(chart="bar", x="k", y=("v",)), out)
    payload = app.to_json()
    json.dumps(payload, allow_nan=False)
    chart = find(payload["view"], "BarChart")
    assert [r["c1"] for r in chart["data"]] == [9007199254740993.0, 5.0, None]
    assert all(isinstance(r["c1"], float) for r in chart["data"][:2])
    table = find(payload["view"], "DataTable")
    assert [r["c1"] for r in table["rows"]] == ["9007199254740993", 5, "NaN"]


def test_check_columns_rejects_non_numeric_y():
    out = QueryOutcome(["vendor", "trips"], [{"vendor": "CMT", "trips": 3}], OUT.stats, False)
    msg = "y column 'vendor' has no numeric values (for example 'CMT'). Numeric columns: trips."
    with pytest.raises(ValueError) as err:
        check_columns(ChartSpec(chart="bar", x="trips", y=("vendor",)), out)
    assert str(err.value) == msg


def test_pie_slice_limit():
    def outcome(n):
        return QueryOutcome(["k", "v"], [{"k": str(i), "v": i} for i in range(n)], OUT.stats, False)

    spec = ChartSpec(chart="pie", x="k", y=("v",))
    check_columns(spec, outcome(20))
    with pytest.raises(ValueError, match="at most 20 slices; this result has 21 rows"):
        check_columns(spec, outcome(21))


def test_check_shape_rejects_repeated_y():
    with pytest.raises(ValueError, match="more than once"):
        check_shape(ChartSpec("bar", x="hour", y=("trips", "trips")))


def test_check_columns_ignores_axes_for_table():
    check_columns(ChartSpec("table", x="nope"), OUT)


def test_mixed_column_is_not_sortable():
    rows = [{"a": 1, "b": 1}, {"a": "9007199254740993", "b": 2}]
    out = QueryOutcome(["a", "b"], rows, OUT.stats, False)
    table = find(view_json(ChartSpec(chart="table"), out), "DataTable")
    assert [c["sortable"] for c in table["columns"]] == [False, True]


def test_query_text_preview_limit_and_overflow():
    rows = [{"n": i} for i in range(12)]
    text = query_text(QueryOutcome(["n"], rows, OUT.stats, False))
    lines = text.splitlines()
    assert sum(1 for line in lines if line.startswith("{")) == 10
    assert text.endswith("2 more rows are not shown here.")


def test_truncated_text_wording():
    out = QueryOutcome(OUT.columns, ROWS, OUT.stats, True)
    assert query_text(out).startswith(
        "First 2 rows only (the query returned more; aggregate or add a LIMIT to see the rest). ClickHouse read"
    )


def test_query_text_keeps_unicode():
    out = QueryOutcome(["city"], [{"city": "Zürich"}], OUT.stats, False)
    assert '{"city": "Zürich"}' in query_text(out)


def test_no_title_means_no_heading():
    assert "Heading" not in node_types(view_json(ChartSpec(chart="table")))


def test_empty_result_is_not_rejected():
    spec = ChartSpec("bar", "hour", ("trips",))
    empty = QueryOutcome(["hour", "trips"], [], OUT.stats, False)
    check_columns(spec, empty)
    assert find(view_json(spec, empty), "BarChart")["data"] == []
    assert query_text(empty).startswith("0 rows returned.")


def test_all_none_y_is_not_rejected():
    out = QueryOutcome(["hour", "trips"], [{"hour": 0, "trips": None}], OUT.stats, False)
    check_columns(ChartSpec("bar", "hour", ("trips",)), out)


def test_none_then_text_y_reports_first_non_none_sample():
    rows = [{"hour": 0, "v": None}, {"hour": 1, "v": "CMT"}, {"hour": 2, "v": "VTS"}]
    out = QueryOutcome(["hour", "v"], rows, OUT.stats, False)
    with pytest.raises(ValueError, match=r"y column 'v' has no numeric values \(for example 'CMT'\)"):
        check_columns(ChartSpec("bar", "hour", ("v",)), out)


def test_numeric_strings_and_words_sortable():
    rows = [{"a": "9007199254740993", "b": "cash"}, {"a": "18014398509481984", "b": "credit"}]
    out = QueryOutcome(["a", "b"], rows, OUT.stats, False)
    table = find(view_json(ChartSpec(chart="table"), out), "DataTable")
    assert [c["sortable"] for c in table["columns"]] == [False, True]


def table_columns(view_json: str) -> dict[str, dict]:
    columns = {}

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "DataTable":
                columns.update({c["header"]: c for c in node["columns"]})
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(json.loads(view_json))
    return columns


def test_large_numeric_columns_get_separators_but_years_do_not():
    out = QueryOutcome(["year", "trips"], [{"year": 2009, "trips": 170_000_000}], OUT.stats, False)
    columns = table_columns(json.dumps(query_view(ChartSpec(chart="table"), out).to_json()))
    assert columns["trips"].get("format") == "number"
    assert "format" not in columns["year"]


def test_cartesian_charts_use_compact_axis_labels():
    view = json.dumps(query_view(ChartSpec(chart="bar", x="hour", y=("trips",)), OUT).to_json())
    assert '"valueFormat": "compact"' in view


def test_terminal_result_has_stats_bars_and_table():
    text = query_terminal(ChartSpec(chart="bar", x="hour", y=("trips",)), OUT)
    assert text.startswith("ClickHouse read 339,897,217 rows")
    assert "```" in text and "| hour | trips |" in text


def test_terminal_pie_shows_shares_of_the_total():
    out = QueryOutcome(["p", "n"], [{"p": "card", "n": 75}, {"p": "cash", "n": 25}], OUT.stats, False)
    text = query_terminal(ChartSpec(chart="pie", x="p", y=("n",)), out)
    assert "75.0%" in text and "25.0%" in text


def test_terminal_names_extra_y_columns_that_only_the_table_shows():
    out = QueryOutcome(["h", "a", "b"], [{"h": 0, "a": 1, "b": 2}], OUT.stats, False)
    assert "Bars show a; b are in the table." in query_terminal(ChartSpec(chart="line", x="h", y=("a", "b")), out)


def test_terminal_skips_bars_for_tables_and_long_results():
    rows = [{"k": str(i), "v": i} for i in range(TERMINAL_BAR_ROWS + 1)]
    out = QueryOutcome(["k", "v"], rows, OUT.stats, False)
    assert "█" not in query_terminal(ChartSpec(chart="bar", x="k", y=("v",)), out)
    assert "█" not in query_terminal(ChartSpec(chart="table"), OUT)


def test_terminal_says_when_the_result_was_truncated():
    out = QueryOutcome(OUT.columns, ROWS, OUT.stats, True)
    assert "aggregate or add a LIMIT" in query_terminal(ChartSpec(chart="table"), out)
