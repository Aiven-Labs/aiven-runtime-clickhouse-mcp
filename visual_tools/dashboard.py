"""The NYC taxi dashboard: fixed queries over the hourly rollup, shown as one view.

nyc_taxi.trips_hourly is a SummingMergeTree table that a materialized view fills as trips are
inserted (see loader/nyc_taxi.py). Reading it means tens of thousands of rows instead of
hundreds of millions. Rows with the same key may not be merged yet, so every query uses sum().
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable

from prefab_ui.actions import SetState, ShowToast
from prefab_ui.actions.mcp import CallTool
from prefab_ui.app import PrefabApp
from prefab_ui.components import (
    Card,
    CardContent,
    Column,
    Grid,
    Heading,
    Label,
    Loader,
    Metric,
    Muted,
    Row,
    Select,
    SelectOption,
)
from prefab_ui.components.control_flow import If
from prefab_ui.components.charts import BarChart, ChartSeries, LineChart
from prefab_ui.rx import RESULT

from .filters import DAYS, PAYMENT_TYPES, Filters
from .render import stats_sentence
from .runner import ClientFactory, QueryOutcome, QueryStats
from .terminal import bars, markdown_table, short_number
from .values import format_bytes, format_count, format_seconds

logger = logging.getLogger("visual-tools")

ROLLUP = "nyc_taxi.trips_hourly"
TABLE_EXISTS_SQL = "SELECT count() FROM system.tables WHERE database = 'nyc_taxi' AND name = 'trips_hourly'"

RAW = "nyc_taxi.trips"
# The rollup leaves out trips with an impossible distance or fare (see CLEAN_TRIPS in
# loader/nyc_taxi.py, which a test keeps equal to this). Raw queries leave them out too, so both
# sources report the same numbers.
CLEAN_TRIPS = "trip_distance BETWEEN 0 AND 100 AND fare_amount BETWEEN 0 AND 500"


@dataclass(frozen=True)
class Source:
    """A table the dashboard can read, and how to express its queries over it."""

    table: str
    label: str  # short, for the Source dropdown
    day: str  # a trip's date
    hour: str  # a trip's hour of day
    trips: str  # number of trips
    trips_if: str  # number of trips meeting a condition, with {} for the condition
    described: str  # how the dashboard's summary names it
    heading: str  # column heading in the terminal's statistics table
    clean: str = ""  # condition that leaves out the trips the rollup leaves out; empty for the rollup


# The same questions, answered from the rollup or from the 340 million raw trips, so the
# dashboard can show what the materialized view saves.
SOURCES = {
    "rollup": Source(
        ROLLUP, "Rollup", "day", "hour", "sum(trips)", "sumIf(trips, {})",
        f"{ROLLUP} (materialized view)",
        "Materialized view",
    ),
    "raw": Source(
        RAW, "Raw trips", "toDate(pickup_datetime)", "toHour(pickup_datetime)", "count()", "countIf({})",
        f"{RAW} (raw table)",
        "Raw table",
        CLEAN_TRIPS,
    ),
}

# The 2010-12 file also holds 9 trips dated 2011-02 (see README). Every dashboard query keeps to
# 2009-2010, so the unfiltered view, a full month range, and either source report the same trips.
LOADED_YEARS = "toYear(day) IN (2009, 2010)"
FIRST_MONTH, LAST_MONTH = "2009-01", "2010-12"
# Told to the model with every dashboard, so it does not mistake the left-out trips for lost data.
DATE_RANGE_NOTE = (
    f"The dashboard covers {FIRST_MONTH} to {LAST_MONTH}; the few trips in the source files dated "
    f"outside those years are left out, so totals can differ slightly from a count of the whole table."
)


def within_loaded_years(filters: Filters) -> Filters:
    """The same filters, with a range edge at the first or last loaded month dropped: every query
    already keeps to those years, so the edge filters nothing and should not be described."""
    return Filters(
        start=None if filters.start == FIRST_MONTH else filters.start,
        end=None if filters.end == LAST_MONTH else filters.end,
        payment=filters.payment,
        days=filters.days,
    )
MONTHS_SQL = f"SELECT DISTINCT formatDateTime(day, '%Y-%m') AS month FROM {ROLLUP} WHERE {LOADED_YEARS} ORDER BY month"


def _where(filters: Filters, source: Source) -> str:
    conditions = [f"toYear({source.day}) IN (2009, 2010)", *filters.conditions(source.day)]
    if source.clean:
        conditions.append(source.clean)
    return f" WHERE {' AND '.join(conditions)}" if conditions else ""


def _per_day(source: Source, weekday_test: str) -> str:
    test = f"toDayOfWeek({source.day}) {weekday_test}"
    days = f"uniqExactIf({source.day}, {test})"
    return f"if({days} = 0, NULL, round({source.trips_if.format(test)} / {days}))"


def _miles_per_trip(source: Source, weekday_test: str) -> str:
    test = f"toDayOfWeek({source.day}) {weekday_test}"
    trips = source.trips_if.format(test)
    return f"if({trips} = 0, NULL, round(sumIf(trip_distance, {test}) / {trips}, 2))"


def queries(filters: Filters = Filters(), source: str = "rollup") -> dict[str, str]:
    """The dashboard queries over `source`, restricted by `filters`."""
    s = SOURCES[source]
    where = _where(filters, s)
    return {
        # Headline numbers. The averages mean something under every filter, unlike card shares,
        # and are NULL when the filters leave no trips. fare_amount and trip_distance are per trip
        # in the raw table and summed per hour in the rollup, so sum() / trips works for both.
        # by_month below gives the title its date range and the month dropdowns a fallback.
        "total": (
            f"SELECT {s.trips} AS total_trips, round({s.trips} / uniqExact({s.day})) AS trips_per_day, "
            f"if({s.trips} = 0, NULL, round(sum(fare_amount) / {s.trips}, 2)) AS avg_fare, "
            f"if({s.trips} = 0, NULL, round(sum(trip_distance) / {s.trips}, 2)) AS avg_miles "
            f"FROM {s.table}{where}"
        ),
        # Average trips per day and average miles per trip at each hour, separately for weekdays
        # and weekends; NULL when the filters leave no days of that kind.
        "by_hour": (
            f"SELECT {s.hour} AS hour, {_per_day(s, '<= 5')} AS weekdays, {_per_day(s, '>= 6')} AS weekends, "
            f"{_miles_per_trip(s, '<= 5')} AS weekday_miles, {_miles_per_trip(s, '>= 6')} AS weekend_miles "
            f"FROM {s.table}{where} GROUP BY hour ORDER BY hour"
        ),
        "by_month": (
            f"SELECT formatDateTime({s.day}, '%Y-%m') AS month, {s.trips} AS trips "
            f"FROM {s.table}{where} GROUP BY month ORDER BY month"
        ),
        "by_weekday": (
            f"SELECT toDayOfWeek({s.day}) AS weekday, {s.trips} AS trips "
            f"FROM {s.table}{where} GROUP BY weekday ORDER BY weekday"
        ),
    }


QUERIES = queries()

WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

Runner = Callable[[str], QueryOutcome]


def table_exists(client_factory: ClientFactory) -> bool:
    client = client_factory()
    try:
        return client.query(TABLE_EXISTS_SQL).result_rows[0][0] > 0
    finally:
        try:
            client.close()
        except Exception:
            logger.warning("Closing the ClickHouse client failed", exc_info=True)


def check_source(source: str) -> None:
    if source not in SOURCES:
        raise ValueError(f"source must be one of {', '.join(SOURCES)}; got {source!r}.")


def run_dashboard(run: Runner, filters: Filters = Filters(), source: str = "rollup") -> dict[str, QueryOutcome]:
    """Run every dashboard query, total first, so an empty result fails fast with a clear message."""
    check_source(source)
    sql = queries(filters, source)
    total = run(sql["total"])
    if _trips(total) == 0:
        if filters.active:
            raise ValueError(f"No trips match these filters ({filters.describe()}).")
        raise ValueError(
            f"{ROLLUP} is empty. Load data with `uv run --frozen python -m loader.nyc_taxi`, then call taxi_dashboard again."
        )
    results = {"total": total}
    results.update({name: run(query) for name, query in sql.items() if name != "total"})
    return results


def available_months(run: Runner) -> list[str]:
    """Every loaded month, for the dashboard's From and To dropdowns."""
    return [row["month"] for row in run(MONTHS_SQL).rows]


def total_stats(results: dict[str, QueryOutcome]) -> QueryStats:
    return sum((outcome.stats for outcome in results.values()), QueryStats())


def clock(hour: int) -> str:
    """0 -> 12 AM, 13 -> 1 PM."""
    return f"{hour % 12 or 12} {'AM' if hour < 12 else 'PM'}"


def with_clock_times(rows: list[dict]) -> list[dict]:
    return [{**row, "time": clock(int(row["hour"]))} for row in rows]


def with_weekday_names(rows: list[dict]) -> list[dict]:
    return [{**row, "weekday": WEEKDAY_NAMES[int(row["weekday"]) - 1]} for row in rows]


def title(results: dict[str, QueryOutcome]) -> str:
    months = results["by_month"].rows
    if not months:
        return "NYC taxi trips"
    return f"NYC taxi trips, {months[0]['month']} to {months[-1]['month']}"


def _trips(outcome: QueryOutcome) -> int:
    return int(outcome.rows[0]["total_trips"] or 0) if outcome.rows else 0


def _dollars(value: Any) -> str:
    return "n/a" if value is None else f"${float(value):.2f}"


def _miles(value: Any) -> str:
    return "n/a" if value is None else f"{float(value):.1f} mi"


def headline(results: dict[str, QueryOutcome]) -> dict[str, str]:
    """The four headline numbers, formatted for display."""
    row = results["total"].rows[0]
    return {
        "trips": short_number(_trips(results["total"])),  # exact count is in the summary line
        "trips_per_day": format_count(int(row["trips_per_day"] or 0)),
        "avg_fare": _dollars(row["avg_fare"]),
        "avg_miles": _miles(row["avg_miles"]),
    }


HEADLINE_LABELS = {
    "trips": "Trips",
    "trips_per_day": "Trips per day",
    "avg_fare": "Average fare",
    "avg_miles": "Average trip",
}


def _summary(results: dict[str, QueryOutcome], filters: Filters, source: str) -> str:
    matching = f" ({filters.describe()})" if filters.active else ""
    return f"{format_count(_trips(results['total']))} trips{matching} from {SOURCES[source].described}"


def dashboard_state(
    results: dict[str, QueryOutcome], filters: Filters = Filters(), source: str = "rollup"
) -> dict[str, Any]:
    """Everything the dashboard app shows, as JSON: its state, replaced whenever a filter changes."""
    stats = total_stats(results)
    return {
        "title": title(results),
        "summary": f"{_summary(results, filters, source)}.",
        **headline(results),
        "clickhouse": f"What ClickHouse did for this view ({len(results)} queries combined):",
        "rows_read": format_count(stats.read_rows),
        "data_read": format_bytes(stats.read_bytes),
        "query_time": format_seconds(stats.elapsed_ns),
        "by_hour": with_clock_times(results["by_hour"].rows),
        "by_weekday": with_weekday_names(results["by_weekday"].rows),
    }


def dashboard_view(
    results: dict[str, QueryOutcome],
    filters: Filters = Filters(),
    months: list[str] | None = None,
    refresh: Callable[..., Any] | str = "dashboard_data",
    source: str = "rollup",
) -> PrefabApp:
    """The dashboard app. Changing a dropdown calls `refresh` (the app-only dashboard_data tool)
    with every filter and the source, and its result replaces the state the charts and statistics
    read. A raw-table refresh takes seconds, so the app says it is querying until the answer lands."""
    months = months or [row["month"] for row in results["by_month"].rows]
    selected = {
        "start": filters.start or (months[0] if months else ""),
        "end": filters.end or (months[-1] if months else ""),
        "payment": filters.payment,
        "days": filters.days,
        "source": source,
    }
    on_change = [
        SetState("loading", True),
        CallTool(
            refresh,
            arguments={key: f"{{{{ {key} }}}}" for key in selected},
            on_success=[SetState("d", RESULT), SetState("loading", False)],
            on_error=[ShowToast("{{ $error }}", variant="error"), SetState("loading", False)],
        ),
    ]
    choices = {
        "start": [(m, m) for m in months],
        "end": [(m, m) for m in months],
        "payment": [("all", "All"), *((p, p) for p in PAYMENT_TYPES)],
        "days": [(day, "All days" if day == "all" else day.capitalize()) for day in DAYS],
        "source": [(key, s.label) for key, s in SOURCES.items()],
    }
    labels = {"start": "From", "end": "To", "payment": "Payment", "days": "Days", "source": "Source"}
    trips = [ChartSeries(dataKey="trips", label="Trips")]
    with Column(gap=4, css_class="p-4") as view:
        Heading("{{ d.title }}")
        with Grid(columns=5, gap=2):
            for key, options in choices.items():
                with Column(gap=1):
                    Label(labels[key])
                    with Select(name=key, value=selected[key], on_change=on_change):
                        for value, label in options:
                            SelectOption(value=value, label=label)
        with If("loading"):
            with Row(gap=2):
                Loader(size="sm")
                Muted("Querying ClickHouse…")
        Muted("{{ d.summary }}")
        with Grid(columns=4):
            for key, label in HEADLINE_LABELS.items():
                with Card():
                    with CardContent(css_class="p-4"):
                        Metric(label=label, value=f"{{{{ d.{key} }}}}")
        # Full width: the weekday commute against weekend nightlife is the dashboard's main story.
        Muted("Trips per day by time of day")
        LineChart(
            data="{{ d.by_hour }}",
            series=[
                ChartSeries(dataKey="weekdays", label="Weekdays"),
                ChartSeries(dataKey="weekends", label="Weekends"),
            ],
            x_axis="time",
            curve="smooth",
            value_format="compact",
        )
        with Grid(columns=2):
            with Column(gap=2):
                Muted("Trips by weekday")
                BarChart(data="{{ d.by_weekday }}", series=trips, x_axis="weekday", value_format="compact")
            with Column(gap=2):
                Muted("Average trip length by time of day (miles)")
                LineChart(
                    data="{{ d.by_hour }}",
                    series=[
                        ChartSeries(dataKey="weekday_miles", label="Weekdays"),
                        ChartSeries(dataKey="weekend_miles", label="Weekends"),
                    ],
                    x_axis="time",
                    curve="smooth",
                )
        # Last, as in the terminal layout: what ClickHouse did comes after what it found.
        Muted("{{ d.clickhouse }}")
        with Grid(columns=3):
            Metric(label="Rows read", value="{{ d.rows_read }}")
            Metric(label="Data read", value="{{ d.data_read }}")
            Metric(label="Query time", value="{{ d.query_time }}")
    state = {"d": dashboard_state(results, filters, source), "loading": False, **selected}
    return PrefabApp(title="NYC taxi dashboard", view=view, state=state)


def dashboard_text(results: dict[str, QueryOutcome], filters: Filters = Filters(), source: str = "rollup") -> str:
    lines = [
        f"{title(results)}: {_summary(results, filters, source)}.",
        f"{stats_sentence(total_stats(results))} (all {len(results)} queries combined)",
        DATE_RANGE_NOTE,
    ]
    h = headline(results)
    lines.append(
        f"{h['trips_per_day']} trips per day; average fare {h['avg_fare']}; average trip {h['avg_miles']}."
    )
    for kind in ("weekdays", "weekends"):
        rows = [r for r in results["by_hour"].rows if r[kind] is not None]
        if rows:
            busiest = max(rows, key=lambda r: r[kind])
            lines.append(
                f"Busiest time on {kind}: {clock(int(busiest['hour']))} ({format_count(int(busiest[kind]))} trips per day)."
            )
    rows = with_weekday_names(results["by_weekday"].rows)
    if rows:
        busiest = max(rows, key=lambda r: r["trips"])
        lines.append(f"Busiest weekday: {busiest['weekday']} ({format_count(int(busiest['trips']))} trips).")
    for kind, column in (("weekdays", "weekday_miles"), ("weekends", "weekend_miles")):
        rows = [r for r in results["by_hour"].rows if r.get(column) is not None]
        if rows:
            longest = max(rows, key=lambda r: r[column])
            lines.append(
                f"Longest average trips on {kind}: {clock(int(longest['hour']))} ({float(longest[column]):.1f} mi)."
            )
    return "\n".join(lines)


def stats_table(stats: QueryStats, source: str) -> str:
    """What ClickHouse did, one metric per row and the source as the column, so a comparison of
    sources is the same table with more columns."""
    column = SOURCES[source].heading
    rows = [
        {"": "Rows read", column: format_count(stats.read_rows)},
        {"": "Data read", column: format_bytes(stats.read_bytes)},
        {"": "Query time", column: format_seconds(stats.elapsed_ns)},
    ]
    return markdown_table(["", column], rows, right=[column])


def dashboard_terminal(results: dict[str, QueryOutcome], filters: Filters = Filters(), source: str = "rollup") -> str:
    """The dashboard for clients that do not render MCP Apps: bars and a table, as text."""
    by_hour = results["by_hour"].rows
    hour_top = max((r[k] or 0 for r in by_hour for k in ("weekdays", "weekends")), default=0)
    hour_sections = [
        part
        for kind in ("weekdays", "weekends")
        if any(r[kind] is not None for r in by_hour)
        for part in (
            f"{kind.capitalize()}:",
            bars([clock(int(r["hour"])) for r in by_hour], [r[kind] or 0 for r in by_hour], top=hour_top),
        )
    ]
    by_month = results["by_month"].rows
    by_weekday = with_weekday_names(results["by_weekday"].rows)
    h = headline(results)
    sections = [
        f"# {title(results)}",
        f"{_summary(results, filters, source)}.",
        markdown_table(list(HEADLINE_LABELS.values()), [{HEADLINE_LABELS[k]: v for k, v in h.items()}]),
        DATE_RANGE_NOTE,
        "## Trips per day by time of day",
        *hour_sections,
        "## Trips by month",
        bars([r["month"] for r in by_month], [int(r["trips"]) for r in by_month]),
        "## Trips by weekday",
        bars([r["weekday"] for r in by_weekday], [int(r["trips"]) for r in by_weekday]),
        f"## What ClickHouse did ({len(results)} queries combined)",
        stats_table(total_stats(results), source),
    ]
    return "\n\n".join(section for section in sections if section)
