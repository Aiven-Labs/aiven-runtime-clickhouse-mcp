"""Optional visual tools for mcp-clickhouse, rendered as MCP Apps with Prefab.

mcp-clickhouse imports the module named by MCP_MIDDLEWARE_MODULE and calls its
setup_middleware(mcp) with the live server before it starts. This package uses that hook to
add tools without patching the upstream server. The hook re-raises exceptions, so nothing
here may raise during setup.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from mcp.types import TextContent, ToolAnnotations
from prefab_ui.app import PrefabApp
from pydantic import Field

from . import runner
from .dashboard import dashboard_text, dashboard_view, run_dashboard, table_exists
from .render import ChartSpec, check_columns, check_shape, query_text, query_view
from .runner import ClientFactory, QueryOutcome, run_select

logger = logging.getLogger("visual-tools")

MAX_ROWS = 5000
READ_ONLY = ToolAnnotations(read_only_hint=True)


def setup_middleware(mcp) -> None:
    register_tools(mcp)


def _result(text: str, app: PrefabApp) -> ToolResult:
    return ToolResult(content=[TextContent(type="text", text=text)], structured_content=app.to_json())


def register_tools(mcp, client_factory: ClientFactory | None = None) -> None:
    # Read runner.default_client when registering, so tests can patch it first.
    factory = client_factory or runner.default_client

    def select(sql: str) -> QueryOutcome:
        return run_select(sql, max_rows=MAX_ROWS, client_factory=factory)

    @mcp.tool(app=True, annotations=READ_ONLY)
    def visualize_query(
        query: Annotated[str, Field(description="One read-only ClickHouse SELECT (or WITH ... SELECT) statement.")],
        chart: Annotated[str, Field(description="bar, line, area, pie, or table.")] = "bar",
        x: Annotated[
            str | None,
            Field(description="Column for the x axis, or the slice names for a pie. Required unless chart is 'table'."),
        ] = None,
        y: Annotated[
            list[str] | None,
            Field(
                description="One or more numeric columns to plot; exactly one for a pie. "
                "Required unless chart is 'table'."
            ),
        ] = None,
        title: Annotated[str | None, Field(description="Optional heading shown above the result.")] = None,
    ) -> ToolResult:
        """Run one read-only ClickHouse SELECT and show the result as a chart and a sortable table,
        with the rows and bytes ClickHouse read and the query time.

        chart: bar, line, area, pie, or table. x: the column for the x axis, or slice names for a
        pie. y: one or more numeric columns to plot (exactly one for a pie). At most 5,000 rows
        are shown.
        """
        spec = ChartSpec(chart=chart, x=x, y=tuple(y or ()), title=title)
        try:
            check_shape(spec)
        except ValueError as e:
            raise ToolError(str(e)) from e
        try:
            outcome = select(query)
        except ValueError as e:
            raise ToolError(str(e)) from e
        except Exception as e:
            raise ToolError(f"Query failed: {e}") from e
        try:
            check_columns(spec, outcome)
        except ValueError as e:
            raise ToolError(str(e)) from e
        return _result(query_text(outcome), query_view(spec, outcome))

    try:
        present = table_exists(factory)
    except Exception as e:
        logger.warning("taxi_dashboard not registered: could not check for nyc_taxi.trips_hourly (%s)", e)
        return
    if not present:
        logger.info("taxi_dashboard not registered: nyc_taxi.trips_hourly does not exist")
        return

    @mcp.tool(app=True, annotations=READ_ONLY)
    def taxi_dashboard() -> ToolResult:
        """Show a dashboard of the loaded NYC taxi trips, answered from the materialized view
        nyc_taxi.trips_hourly: trips by hour, tips as % of fares by payment type, trips by month and
        by weekday, with combined ClickHouse query statistics."""
        try:
            results = run_dashboard(select)
        except ValueError as e:
            raise ToolError(str(e)) from e
        except Exception as e:
            raise ToolError(f"Dashboard query failed: {e}") from e
        return _result(dashboard_text(results), dashboard_view(results))
