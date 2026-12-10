"""Optional visual tools for mcp-clickhouse, rendered as MCP Apps with Prefab.

mcp-clickhouse imports the module named by MCP_MIDDLEWARE_MODULE and calls its
setup_middleware(mcp) with the live server before it starts. This package uses that hook to
add tools without patching the upstream server. The hook re-raises exceptions, so nothing
here may raise during setup.
"""

from __future__ import annotations

import base64
import logging
from pathlib import Path
from typing import Annotated, Any, Callable

from fastmcp import Context
from fastmcp.apps.config import AppConfig
from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from mcp.types import Icon, TextContent, ToolAnnotations
from prefab_ui.app import PrefabApp
from pydantic import Field

from . import runner
from .clients import renders_apps
from .dashboard import (
    available_months,
    dashboard_state,
    dashboard_terminal,
    dashboard_text,
    dashboard_view,
    run_dashboard,
    table_exists,
    within_loaded_years,
)
from .filters import Filters
from .render import ChartSpec, check_columns, check_shape, query_terminal, query_text, query_view
from .runner import ClientFactory, QueryOutcome, run_select

logger = logging.getLogger("visual-tools")

MAX_ROWS = 5000
READ_ONLY = ToolAnnotations(read_only_hint=True)

Start = Annotated[str | None, Field(description="First month to include, as YYYY-MM. Default: the first loaded month.")]
End = Annotated[str | None, Field(description="Last month to include, as YYYY-MM. Default: the last loaded month.")]
Payment = Annotated[str, Field(description="all, cash, credit, free (no charge), dispute, or unknown.")]
Days = Annotated[str, Field(description="all, weekdays (Monday to Friday), or weekends.")]
SourceTable = Annotated[
    str,
    Field(
        description="rollup (the materialized view, the default) or raw (all 340 million trips, to show "
        "how much reading the rollup saves; takes seconds)."
    ),
]


def setup_middleware(mcp) -> None:
    set_icon(mcp)
    register_tools(mcp)


ICON = Path(__file__).with_name("icon.png")


def set_icon(mcp) -> None:
    """Advertise icon.png in serverInfo.icons. Claude shows it in MCP App title bars and on
    Artifacts tiles, and accepts it only as an inline PNG or JPEG data URI under about 10 KB.
    mcp-clickhouse builds the server without icons and FastMCP has no setter, so this sets the
    low-level server's field, which it reads when it first builds serverInfo."""
    try:
        data = base64.b64encode(ICON.read_bytes()).decode()
        mcp._mcp_server.icons = [Icon(src=f"data:image/png;base64,{data}", mimeType="image/png", sizes=["96x96"])]
    except Exception:
        logger.warning("Server icon not set", exc_info=True)


# Appended to the model's summary when the client renders the app: the model never sees the app,
# so without this it may contradict a user who describes what is on screen.
APP_NOTE = (
    "The user sees an interactive app rendered from this result; you see only this summary. "
    "If the user describes what the app shows, trust their description."
)


def _result(
    ctx: Context, summary: Callable[[], str], view: Callable[[], PrefabApp], terminal: Callable[[], str]
) -> ToolResult:
    """The app plus a summary for the model when the client renders MCP Apps; otherwise a
    terminal layout alone, so text-only clients are not sent a UI they cannot show."""
    if renders_apps(ctx):
        text = f"{summary()}\n\n{APP_NOTE}"
        return ToolResult(content=[TextContent(type="text", text=text)], structured_content=view().to_json())
    return ToolResult(content=[TextContent(type="text", text=terminal())])


def register_tools(mcp, client_factory: ClientFactory | None = None) -> None:
    # Read runner.default_client when registering, so tests can patch it first.
    factory = client_factory or runner.default_client

    def select(sql: str) -> QueryOutcome:
        return run_select(sql, max_rows=MAX_ROWS, client_factory=factory)

    @mcp.tool(app=True, annotations=READ_ONLY)
    def visualize_query(
        ctx: Context,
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
        are shown. In clients that do not render apps, the text result is preformatted for display;
        show it as is.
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
        return _result(
            ctx, lambda: query_text(outcome), lambda: query_view(spec, outcome), lambda: query_terminal(spec, outcome)
        )

    try:
        present = table_exists(factory)
    except Exception as e:
        logger.warning("taxi_dashboard not registered: could not check for nyc_taxi.trips_hourly (%s)", e)
        return
    if not present:
        logger.info("taxi_dashboard not registered: nyc_taxi.trips_hourly does not exist")
        return

    def dashboard(start: str | None, end: str | None, payment: str, days: str, source: str):
        try:
            filters = within_loaded_years(Filters(start=start, end=end, payment=payment, days=days))
            return filters, run_dashboard(select, filters, source)
        except ValueError as e:
            raise ToolError(str(e)) from e
        except Exception as e:
            raise ToolError(f"Dashboard query failed: {e}") from e

    def months() -> list[str] | None:
        try:
            return available_months(select)
        except Exception:
            # The dropdowns fall back to the months in the current result.
            logger.warning("Listing the loaded months failed", exc_info=True)
            return None

    @mcp.tool(app=AppConfig(visibility=["app"]), annotations=READ_ONLY)
    def dashboard_data(
        start: Start = None, end: End = None, payment: Payment = "all", days: Days = "all", source: SourceTable = "rollup"
    ) -> dict[str, Any]:
        """Data for the taxi_dashboard app when its filters change. Called by the app."""
        filters, results = dashboard(start, end, payment, days, source)
        return dashboard_state(results, filters, source)

    @mcp.tool(app=True, annotations=READ_ONLY)
    def taxi_dashboard(
        ctx: Context,
        start: Start = None,
        end: End = None,
        payment: Payment = "all",
        days: Days = "all",
        source: SourceTable = "rollup",
    ) -> ToolResult:
        """Show a dashboard of the loaded NYC taxi trips, answered from the materialized view
        nyc_taxi.trips_hourly: trips by hour, tips as % of fares by payment type, trips by month and
        by weekday, with combined ClickHouse query statistics. Optional filters: a month range,
        a payment type, and weekdays or weekends; source=raw answers the same questions from the
        raw trips table instead, to compare. The app has dropdowns for all of these. In clients
        that do not render apps, the text result is preformatted for display; show it as is."""
        filters, results = dashboard(start, end, payment, days, source)
        return _result(
            ctx,
            lambda: dashboard_text(results, filters, source),
            lambda: dashboard_view(results, filters, months(), dashboard_data, source),
            lambda: dashboard_terminal(results, filters, source),
        )
