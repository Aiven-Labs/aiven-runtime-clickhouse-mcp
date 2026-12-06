"""The NYC taxi dashboard: fixed queries over the hourly rollup, shown as one view.

nyc_taxi.trips_hourly is a SummingMergeTree table that a materialized view fills as trips are
inserted (see loader/nyc_taxi.py). Reading it means tens of thousands of rows instead of
hundreds of millions. Rows with the same key may not be merged yet, so every query uses sum().
"""

from __future__ import annotations

import logging
from typing import Callable

from prefab_ui.app import PrefabApp
from prefab_ui.components import Column, Grid, Heading, Muted
from prefab_ui.components.charts import BarChart, ChartSeries, LineChart

from .render import stats_sentence, stats_strip
from .runner import ClientFactory, QueryOutcome, QueryStats
from .terminal import bars, markdown_table
from .values import format_count

logger = logging.getLogger("visual-tools")

ROLLUP = "nyc_taxi.trips_hourly"
TABLE_EXISTS_SQL = "SELECT count() FROM system.tables WHERE database = 'nyc_taxi' AND name = 'trips_hourly'"

QUERIES = {
    "total": f"SELECT sum(trips) AS trips FROM {ROLLUP}",
    "by_hour": f"SELECT hour, sum(trips) AS trips FROM {ROLLUP} GROUP BY hour ORDER BY hour",
    "tip_by_payment": (
        f"SELECT toString(payment_type) AS payment_type, sum(trips) AS trips, "
        f"round(100 * sum(tip_amount) / sum(fare_amount), 1) AS tip_pct "
        f"FROM {ROLLUP} GROUP BY payment_type ORDER BY trips DESC"
    ),
    "by_month": (
        # The 2010-12 file also holds 9 trips dated 2011-02 (see README); keep the month chart to 2009-2010.
        f"SELECT toString(toStartOfMonth(day)) AS month, sum(trips) AS trips FROM {ROLLUP} "
        f"WHERE toYear(day) IN (2009, 2010) GROUP BY month ORDER BY month"
    ),
    "by_weekday": f"SELECT toDayOfWeek(day) AS weekday, sum(trips) AS trips FROM {ROLLUP} GROUP BY weekday ORDER BY weekday",
}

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


def run_dashboard(run: Runner) -> dict[str, QueryOutcome]:
    """Run every dashboard query, total first, so an empty rollup fails fast with a clear message."""
    total = run(QUERIES["total"])
    if _trips(total) == 0:
        raise ValueError(
            f"{ROLLUP} is empty. Load data with `uv run --frozen python -m loader.nyc_taxi`, then call taxi_dashboard again."
        )
    results = {"total": total}
    results.update({name: run(sql) for name, sql in QUERIES.items() if name != "total"})
    return results


def total_stats(results: dict[str, QueryOutcome]) -> QueryStats:
    return sum((outcome.stats for outcome in results.values()), QueryStats())


def with_weekday_names(rows: list[dict]) -> list[dict]:
    return [{**row, "weekday": WEEKDAY_NAMES[int(row["weekday"]) - 1]} for row in rows]


def title(results: dict[str, QueryOutcome]) -> str:
    months = results["by_month"].rows
    if not months:
        return "NYC taxi trips"
    return f"NYC taxi trips, {months[0]['month'][:7]} to {months[-1]['month'][:7]}"


def _trips(outcome: QueryOutcome) -> int:
    return int(outcome.rows[0]["trips"] or 0) if outcome.rows else 0


def dashboard_view(results: dict[str, QueryOutcome]) -> PrefabApp:
    trips = [ChartSeries(dataKey="trips", label="Trips")]
    with Column(gap=4, css_class="p-4") as view:
        Heading(title(results))
        Muted(
            f"{format_count(_trips(results['total']))} trips, answered from {ROLLUP}, the rollup a materialized view keeps up to date. "
            f"Statistics for all {len(results)} queries combined:"
        )
        stats_strip(total_stats(results))
        with Grid(columns=2):
            with Column(gap=2):
                Muted("Trips by hour of day")
                BarChart(data=results["by_hour"].rows, series=trips, x_axis="hour", value_format="compact")
            with Column(gap=2):
                Muted("Tips as % of fares, by payment type (card tips only; cash tips are not recorded)")
                BarChart(
                    data=results["tip_by_payment"].rows,
                    series=[ChartSeries(dataKey="tip_pct", label="Tip %")],
                    x_axis="payment_type",
                )
            with Column(gap=2):
                Muted("Trips by month")
                LineChart(data=results["by_month"].rows, series=trips, x_axis="month", value_format="compact")
            with Column(gap=2):
                Muted("Trips by weekday")
                BarChart(
                    data=with_weekday_names(results["by_weekday"].rows),
                    series=trips,
                    x_axis="weekday",
                    value_format="compact",
                )
    return PrefabApp(title="NYC taxi dashboard", view=view)


def dashboard_text(results: dict[str, QueryOutcome]) -> str:
    lines = [
        f"{title(results)}: {format_count(_trips(results['total']))} trips.",
        f"{stats_sentence(total_stats(results))} (all {len(results)} queries combined, "
        f"from {ROLLUP}, the rollup a materialized view keeps up to date)",
    ]
    tips = ", ".join(
        f"{r['payment_type']} {'n/a' if r['tip_pct'] is None else str(r['tip_pct']) + '%'}"
        for r in results["tip_by_payment"].rows
    )
    if tips:
        lines.append(f"Tips as % of fares, by payment type: {tips} (cash tips are not recorded).")
    for label, rows, key in (
        ("hour", results["by_hour"].rows, "hour"),
        ("weekday", with_weekday_names(results["by_weekday"].rows), "weekday"),
    ):
        if rows:
            busiest = max(rows, key=lambda r: r["trips"])
            lines.append(f"Busiest {label}: {busiest[key]} ({format_count(int(busiest['trips']))} trips).")
    return "\n".join(lines)


def dashboard_terminal(results: dict[str, QueryOutcome]) -> str:
    """The dashboard for clients that do not render MCP Apps: bars and a table, as text."""
    by_hour = results["by_hour"].rows
    by_month = results["by_month"].rows
    by_weekday = with_weekday_names(results["by_weekday"].rows)
    tips = [
        {"Payment type": r["payment_type"], "Trips": int(r["trips"]), "Tip %": r["tip_pct"]}
        for r in results["tip_by_payment"].rows
    ]
    sections = [
        f"# {title(results)}",
        f"{format_count(_trips(results['total']))} trips, answered from {ROLLUP}. "
        f"All {len(results)} queries combined: {stats_sentence(total_stats(results))}",
        "## Trips by hour",
        bars([f"{int(r['hour']):02d}" for r in by_hour], [int(r["trips"]) for r in by_hour]),
        "## Tips as % of fares, by payment type",
        markdown_table(["Payment type", "Trips", "Tip %"], tips),
        "Cash tips are not recorded, so only card tip rates are meaningful.",
        "## Trips by month",
        bars([r["month"][:7] for r in by_month], [int(r["trips"]) for r in by_month]),
        "## Trips by weekday",
        bars([r["weekday"] for r in by_weekday], [int(r["trips"]) for r in by_weekday]),
    ]
    return "\n\n".join(section for section in sections if section)
