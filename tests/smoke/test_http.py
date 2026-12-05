"""Smoke tests against a running server. Local: see README "Tests". Deployed: set MCP_URL.

Needs CLICKHOUSE_MCP_AUTH_TOKEN for a bearer-token server. Importing mcp-clickhouse loads the
repo's .env, so against a deployment export that server's token explicitly, or the local one is
sent. Against a server using Google sign-in, only the two tests that need no token apply. The
visual-tools tests expect MCP_MIDDLEWARE_MODULE to be visual_tools, the default.
"""

import json
import os
import urllib.error
import urllib.request

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

pytestmark = pytest.mark.smoke

URL = os.environ.get("MCP_URL", "http://localhost:8000").rstrip("/")
TOKEN = os.environ.get("CLICKHOUSE_MCP_AUTH_TOKEN", "")
HOURLY = (
    "SELECT toHour(pickup_datetime) AS hour, count() AS trips "
    "FROM nyc_taxi.trips GROUP BY hour ORDER BY hour"
)


@pytest.fixture
def client():
    if not TOKEN:
        pytest.fail("Set CLICKHOUSE_MCP_AUTH_TOKEN to the server's bearer token (from .env locally).")
    return Client(f"{URL}/mcp", auth=TOKEN)


def post_tools_list(token: str | None) -> urllib.error.HTTPError:
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
    request = urllib.request.Request(f"{URL}/mcp", data=body, method="POST", headers=headers)
    with pytest.raises(urllib.error.HTTPError) as error:
        urllib.request.urlopen(request, timeout=15)
    return error.value


def test_health_is_ok_without_a_token():
    # /health also checks that the server can reach ClickHouse.
    try:
        urllib.request.urlopen(f"{URL}/health", timeout=15)
    except urllib.error.HTTPError as e:
        pytest.fail(f"/health returned {e.code}: the server is up but cannot reach ClickHouse (check CLICKHOUSE_*).")


def test_mcp_rejects_requests_without_a_valid_token():
    for token in (None, "not-the-token"):
        error = post_tools_list(token)
        assert error.code == 401
        assert error.headers.get("WWW-Authenticate", "").startswith("Bearer")


async def test_upstream_and_visual_tools_are_listed(client):
    async with client:
        names = {t.name for t in await client.list_tools()}
    assert {"run_query", "list_databases", "list_tables", "visualize_query", "taxi_dashboard"} <= names


async def test_upstream_run_query_works_as_the_readonly_user(client):
    async with client:
        result = await client.call_tool("run_query", {"query": "SELECT count() AS n FROM nyc_taxi.trips"})
    assert '"n"' in result.content[0].text


async def test_clickhouse_refuses_writes_and_other_tables(client):
    async with client:
        # A Memory table would leave nothing behind even if the write were allowed.
        write = await client.call_tool(
            "run_query",
            {"query": "CREATE TABLE nyc_taxi._smoke_probe (x UInt8) ENGINE = Memory"},
            raise_on_error=False,
        )
        other = await client.call_tool("run_query", {"query": "SELECT count() FROM system.users"}, raise_on_error=False)
    assert write.is_error, "the read-only user was able to create a table"
    # 164 READONLY (the server's readonly setting) or 497 ACCESS_DENIED (the grants)
    assert any(code in write.content[0].text for code in ("Code: 164", "Code: 497")), write.content[0].text
    assert other.is_error and "Code: 497" in other.content[0].text, other.content[0].text


async def test_visualize_query_returns_ui_and_stats(client):
    async with client:
        result = await client.call_tool("visualize_query", {"query": HOURLY, "chart": "bar", "x": "hour", "y": ["trips"]})
    assert "$prefab" in result.structured_content
    assert "ClickHouse read" in result.content[0].text


async def test_taxi_dashboard_returns_ui(client):
    async with client:
        result = await client.call_tool("taxi_dashboard", {})
    assert "$prefab" in result.structured_content
    assert "nyc_taxi.trips_hourly" in result.content[0].text


async def test_visualize_query_reports_bad_columns_to_the_model(client):
    async with client:
        with pytest.raises(ToolError, match="Available columns: hour, trips"):
            await client.call_tool("visualize_query", {"query": HOURLY, "x": "hour", "y": ["fare"]})
