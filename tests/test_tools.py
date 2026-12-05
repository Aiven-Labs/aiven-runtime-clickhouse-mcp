import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

from tests.fakes import FakeClient, fake_clickhouse
from visual_tools import register_tools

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
        result = await client.call_tool("visualize_query", {"query": QUERY, "chart": "bar", "x": "hour", "y": ["trips"]})
    assert "$prefab" in result.structured_content
    assert result.content[0].text.startswith("2 rows returned. ClickHouse read 339,897,217 rows")


async def test_bad_chart_is_rejected_before_any_query():
    made: list[FakeClient] = []
    factory = fake_clickhouse()

    def tracking() -> FakeClient:
        made.append(factory())
        return made[-1]

    mcp = FastMCP("t")
    register_tools(mcp, client_factory=tracking)
    before = len(made)  # register_tools used one client for the table check
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="chart must be one of"):
            await client.call_tool("visualize_query", {"query": QUERY, "chart": "radar"})
    assert len(made) == before


async def test_unknown_column_lists_available_columns():
    mcp = FastMCP("t")
    register_tools(mcp, client_factory=fake_clickhouse())
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="Available columns: hour, trips"):
            await client.call_tool("visualize_query", {"query": QUERY, "x": "hour", "y": ["fare"]})


async def test_clickhouse_errors_are_reported_to_the_model():
    mcp = FastMCP("t")
    register_tools(mcp, client_factory=fake_clickhouse(fail_queries=True))
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="ClickHouse rejected the query: Code: 47"):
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
    async with Client(mcp) as client:
        result = await client.call_tool("taxi_dashboard", {})
    assert "$prefab" in result.structured_content
    assert "339,897,217 trips" in result.content[0].text
