"""Prefab views and text summaries for query results."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass

from prefab_ui.app import PrefabApp
from prefab_ui.components import Column, DataTable, DataTableColumn, Grid, Heading, Metric, Muted
from prefab_ui.components.charts import AreaChart, BarChart, ChartSeries, LineChart, PieChart

from .runner import QueryOutcome, QueryStats
from .terminal import bars, markdown_table
from .values import format_bytes, format_count, format_seconds

CHART_TYPES = ("bar", "line", "area", "pie", "table")
PREVIEW_ROWS = 10
PIE_MAX_SLICES = 20
TERMINAL_BAR_ROWS = 30


@dataclass(frozen=True)
class ChartSpec:
    chart: str = "bar"
    x: str | None = None
    y: tuple[str, ...] = ()
    title: str | None = None


def check_shape(spec: ChartSpec) -> None:
    """Checks that need no query result, so bad arguments fail before ClickHouse runs anything."""
    if spec.chart not in CHART_TYPES:
        raise ValueError(f"chart must be one of {', '.join(CHART_TYPES)}; got {spec.chart!r}.")
    if spec.chart == "table":
        return
    if not spec.x:
        raise ValueError(f"A {spec.chart} chart needs x: the column for the x axis, or slice names for pie.")
    if not spec.y:
        raise ValueError(f"A {spec.chart} chart needs y: one or more numeric columns.")
    if spec.chart == "pie" and len(spec.y) != 1:
        raise ValueError("A pie chart takes exactly one y column.")
    dupes = sorted({c for c in spec.y if spec.y.count(c) > 1})
    if dupes:
        raise ValueError(f"y lists a column more than once: {', '.join(dupes)}.")


def numeric(value: object) -> float | None:
    """A finite float for ints, floats and numeric strings; None for anything else."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def check_columns(spec: ChartSpec, outcome: QueryOutcome) -> None:
    if spec.chart == "table":
        return
    columns = outcome.columns
    unknown = [c for c in (spec.x, *spec.y) if c and c not in columns]
    if unknown:
        raise ValueError(f"Unknown column(s): {', '.join(unknown)}. Available columns: {', '.join(columns)}.")
    numeric_columns = [c for c in columns if any(numeric(row.get(c)) is not None for row in outcome.rows)]
    for y in spec.y:
        sample = next((row[y] for row in outcome.rows if row.get(y) is not None), None)
        if sample is not None and y not in numeric_columns:
            raise ValueError(
                f"y column {y!r} has no numeric values (for example {sample!r}). "
                f"Numeric columns: {', '.join(numeric_columns) or 'none'}."
            )
    if spec.chart == "pie" and len(outcome.rows) > PIE_MAX_SLICES:
        raise ValueError(
            f"A pie chart shows at most {PIE_MAX_SLICES} slices; this result has {len(outcome.rows)} rows. "
            f"Use a bar chart, or GROUP BY and LIMIT to {PIE_MAX_SLICES} rows or fewer."
        )


def stats_strip(stats: QueryStats) -> None:
    with Grid(columns=3):
        Metric(label="Rows read", value=format_count(stats.read_rows))
        Metric(label="Data read", value=format_bytes(stats.read_bytes))
        Metric(label="Query time", value=format_seconds(stats.elapsed_ns))


def stats_sentence(stats: QueryStats) -> str:
    return (
        f"ClickHouse read {format_count(stats.read_rows)} rows ({format_bytes(stats.read_bytes)}) "
        f"in {format_seconds(stats.elapsed_ns)}."
    )


def _chart(spec: ChartSpec, rows: list[dict], keys: dict[str, str]) -> None:
    y_keys = {keys[y] for y in spec.y}
    data = [{k: (numeric(v) if k in y_keys else v) for k, v in row.items()} for row in rows]
    series = [ChartSeries(dataKey=keys[y], label=y) for y in spec.y]
    if spec.chart == "bar":
        BarChart(data=data, series=series, x_axis=keys[spec.x], value_format="compact")
    elif spec.chart == "line":
        LineChart(data=data, series=series, x_axis=keys[spec.x], value_format="compact")
    elif spec.chart == "area":
        AreaChart(data=data, series=series, x_axis=keys[spec.x], value_format="compact")
    elif spec.chart == "pie":
        PieChart(data=data, data_key=keys[spec.y[0]], name_key=keys[spec.x], show_legend=True)


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _mixed(column: str, rows: list[dict]) -> bool:
    values = [row[column] for row in rows]
    has_text = any(isinstance(v, str) for v in values)
    has_number = any(_is_number(v) for v in values)
    numeric_text = any(isinstance(v, str) and numeric(v) is not None for v in values)
    return (has_number and has_text) or numeric_text


def _separated(column: str, rows: list[dict]) -> bool:
    """Numeric columns with values of 10,000 or more get thousands separators; smaller ones,
    such as years, are left alone so 2009 does not become 2,009."""
    values = [row[column] for row in rows if row[column] is not None]
    return bool(values) and all(_is_number(v) for v in values) and max(abs(v) for v in values) >= 10_000


def query_view(spec: ChartSpec, outcome: QueryOutcome) -> PrefabApp:
    # Positional keys: the table treats "." in a key as a nested path, and ClickHouse names
    # unaliased expressions like quantile(0.5)(fare_amount).
    keys = {name: f"c{i}" for i, name in enumerate(outcome.columns)}
    rows = [{keys[c]: row[c] for c in outcome.columns} for row in outcome.rows]
    with Column(gap=4, css_class="p-4") as view:
        if spec.title:
            Heading(spec.title)
        stats_strip(outcome.stats)
        if spec.chart != "table":
            _chart(spec, rows, keys)
        DataTable(
            # Columns mixing numbers and strings, or holding numbers as strings, are not sortable:
            # the table's auto-sort compares them as text.
            columns=[
                DataTableColumn(
                    key=keys[c],
                    header=c,
                    sortable=not _mixed(c, outcome.rows),
                    format="number" if _separated(c, outcome.rows) else None,
                )
                for c in outcome.columns
            ],
            rows=rows,
            search=True,
            paginated=True,
            page_size=10,
        )
        if outcome.truncated:
            Muted(f"Showing the first {format_count(len(outcome.rows))} rows.")
    return PrefabApp(title=spec.title or "Query result", view=view)


def query_text(outcome: QueryOutcome) -> str:
    """Summary for clients that do not render MCP Apps, and context for the model."""
    n = format_count(len(outcome.rows))
    if outcome.truncated:
        returned = f"First {n} rows only (the query returned more; aggregate or add a LIMIT to see the rest)"
    else:
        returned = f"{n} rows returned"
    lines = [f"{returned}. {stats_sentence(outcome.stats)}", "Columns: " + ", ".join(outcome.columns)]
    lines += [json.dumps(row, ensure_ascii=False) for row in outcome.rows[:PREVIEW_ROWS]]
    if len(outcome.rows) > PREVIEW_ROWS:
        lines.append(f"{format_count(len(outcome.rows) - PREVIEW_ROWS)} more rows are not shown here.")
    return "\n".join(lines)


def _terminal_chart(spec: ChartSpec, outcome: QueryOutcome) -> list[str]:
    """Bars for a chart of at most TERMINAL_BAR_ROWS rows; nothing for tables or longer results."""
    if spec.chart == "table" or not spec.x or not spec.y or len(outcome.rows) > TERMINAL_BAR_ROWS:
        return []
    y = spec.y[0]
    values = [numeric(row.get(y)) for row in outcome.rows]
    if all(v is None for v in values):
        return []
    labels = ["" if row.get(spec.x) is None else str(row.get(spec.x)) for row in outcome.rows]
    numbers = [v or 0.0 for v in values]
    if spec.chart == "pie":
        total = sum(v for v in numbers if v > 0)
        shares = [100 * v / total if total else 0.0 for v in numbers]
        return [bars(labels, shares, fmt=lambda v: f"{v:.1f}%")]
    parts = [bars(labels, numbers)]
    if len(spec.y) > 1:
        parts.append(f"Bars show {y}; {', '.join(spec.y[1:])} are in the table.")
    return parts


def query_terminal(spec: ChartSpec, outcome: QueryOutcome) -> str:
    """The result for clients that do not render MCP Apps: bars and a markdown table, as text."""
    sections = [f"# {spec.title}"] if spec.title else []
    sections.append(stats_sentence(outcome.stats))
    sections += _terminal_chart(spec, outcome)
    sections.append(markdown_table(outcome.columns, outcome.rows))
    if outcome.truncated:
        sections.append(
            f"The query returned more than {format_count(len(outcome.rows))} rows; aggregate or add a LIMIT to see the rest."
        )
    return "\n\n".join(sections)
