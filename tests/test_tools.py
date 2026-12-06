import pytest
from fastmcp import Client, FastMCP
from fastmcp.apps.config import UI_EXTENSION_ID
from fastmcp.exceptions import ToolError
from mcp.client import advertise

from tests.fakes import FakeClient, fake_clickhouse
from visual_tools import MAX_ROWS, register_tools

APPS = [advertise(UI_EXTENSION_ID, {})]  # a client that declares MCP Apps support, like claude.ai
QUERY = "SELECT toHour(pickup_datetime) AS hour, count() AS trips FROM nyc_taxi.trips GROUP BY hour ORDER BY hour"


async def tool_names(mcp: FastMCP) -> set[str]:
    async with Client(mcp) as client:
        return {t.name for t in await client.list_tools()}


async def test_visualize_query_is_a_read_only_app_tool_returning_ui_and_text():
    mcp = FastMCP("t")
    register_tools(mcp, client_factory=fake_clickhouse())
    async with Client(mcp) as client:
        tool = next(t for t in await client.list_tools() if t.name == "visualize_query")
    assert tool.meta["ui"]["resourceUri"].startswith("ui://")
    assert tool.annotations.read_only_hint is True
    async with Client(mcp, extensions=APPS) as client:
        result = await client.call_tool("visualize_query", {"query": QUERY, "chart": "bar", "x": "hour", "y": ["trips"]})
    assert "$prefab" in result.structured_content
    assert result.content[0].text.startswith("2 rows returned. ClickHouse read 339,897,217 rows")


async def test_bad_chart_is_rejected_before_any_query():
    made: list[FakeClient] = []
    factory = fake_clickhouse()

    def tracking() -> FakeClient:
        made.append(factory())
        return made[-1]

    mcp = FastMCP("t", mask_error_details=True)
    register_tools(mcp, client_factory=tracking)
    before = len(made)  # register_tools used one client for the table check
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="chart must be one of"):
            await client.call_tool("visualize_query", {"query": QUERY, "chart": "radar"})
    assert len(made) == before


async def test_unknown_column_lists_available_columns():
    mcp = FastMCP("t", mask_error_details=True)
    register_tools(mcp, client_factory=fake_clickhouse())
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="Available columns: hour, trips"):
            await client.call_tool("visualize_query", {"query": QUERY, "x": "hour", "y": ["fare"]})


async def test_clickhouse_errors_are_reported_to_the_model():
    mcp = FastMCP("t", mask_error_details=True)
    register_tools(mcp, client_factory=fake_clickhouse(fail_queries=True))
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="Query failed: Code: 47"):
            await client.call_tool("visualize_query", {"query": "SELECT nope", "chart": "table"})


@pytest.mark.parametrize("present", [True, False])
async def test_dashboard_registered_only_when_table_exists(present):
    mcp = FastMCP("t")
    register_tools(mcp, client_factory=fake_clickhouse(table_present=present))
    names = await tool_names(mcp)
    assert "visualize_query" in names
    assert ("taxi_dashboard" in names) is present


async def test_unreachable_clickhouse_at_startup_does_not_raise():
    def unreachable():
        raise ConnectionError("connection refused")

    mcp = FastMCP("t")
    register_tools(mcp, client_factory=unreachable)  # must not raise: the upstream hook re-raises
    names = await tool_names(mcp)
    assert "visualize_query" in names
    assert "taxi_dashboard" not in names


async def test_taxi_dashboard_returns_ui_and_text():
    mcp = FastMCP("t")
    register_tools(mcp, client_factory=fake_clickhouse())
    async with Client(mcp, extensions=APPS) as client:
        result = await client.call_tool("taxi_dashboard", {})
    assert "$prefab" in result.structured_content
    assert "339,897,217 trips" in result.content[0].text


async def test_taxi_dashboard_sends_text_only_clients_the_terminal_layout_and_no_ui():
    mcp = FastMCP("t")
    register_tools(mcp, client_factory=fake_clickhouse())
    async with Client(mcp) as client:
        result = await client.call_tool("taxi_dashboard", {})
    assert result.structured_content is None
    text = result.content[0].text
    assert text.startswith("# NYC taxi trips, 2009-01 to 2010-12")
    assert "## Trips by hour" in text and "█" in text
    assert "| Payment type | Trips | Tip % |" in text


async def test_visualize_query_sends_text_only_clients_bars_and_a_table():
    mcp = FastMCP("t")
    register_tools(mcp, client_factory=fake_clickhouse())
    async with Client(mcp) as client:
        result = await client.call_tool(
            "visualize_query", {"query": QUERY, "chart": "bar", "x": "hour", "y": ["trips"], "title": "By hour"}
        )
    assert result.structured_content is None
    text = result.content[0].text
    assert text.startswith("# By hour\n\nClickHouse read 339,897,217 rows")
    assert "0 ██████████████████████████████  13.4M" in text
    assert "| 0 | 13,437,340 |" in text


async def test_empty_query_message_is_not_blamed_on_clickhouse():
    mcp = FastMCP("t", mask_error_details=True)
    register_tools(mcp, client_factory=fake_clickhouse())
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="The query is empty.") as exc:
            await client.call_tool("visualize_query", {"query": "  ;  ", "chart": "table"})
    assert "Query failed" not in str(exc.value)


async def test_empty_rollup_message_reaches_the_model_unprefixed():
    mcp = FastMCP("t", mask_error_details=True)
    register_tools(mcp, client_factory=fake_clickhouse(empty_rollup=True))
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="nyc_taxi.trips_hourly is empty") as exc:
            await client.call_tool("taxi_dashboard", {})
    assert "Dashboard query failed" not in str(exc.value)


async def test_dashboard_clickhouse_errors_are_reported_to_the_model():
    mcp = FastMCP("t", mask_error_details=True)
    register_tools(mcp, client_factory=fake_clickhouse(table_present=True, fail_queries=True))
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="Dashboard query failed: Code: 47"):
            await client.call_tool("taxi_dashboard", {})


async def test_taxi_dashboard_is_a_read_only_app_tool():
    mcp = FastMCP("t")
    register_tools(mcp, client_factory=fake_clickhouse())
    async with Client(mcp) as client:
        tool = next(t for t in await client.list_tools() if t.name == "taxi_dashboard")
    assert tool.annotations.read_only_hint is True
    assert tool.meta["ui"]["resourceUri"].startswith("ui://")


async def test_visualize_query_schema_describes_its_arguments():
    mcp = FastMCP("t")
    register_tools(mcp, client_factory=fake_clickhouse())
    async with Client(mcp) as client:
        tool = next(t for t in await client.list_tools() if t.name == "visualize_query")
    props = tool.input_schema["properties"]
    assert "Required unless chart is 'table'" in props["x"]["description"]
    assert props["y"]["description"]
    assert props["title"]["description"]
    assert f"{MAX_ROWS:,}" in tool.description
