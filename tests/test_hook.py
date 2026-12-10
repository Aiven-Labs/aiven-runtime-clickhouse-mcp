import logging

import pytest
from fastmcp import Client, FastMCP
from mcp_clickhouse.mcp_middleware_hook import setup_middleware as upstream_hook

import visual_tools.runner
from tests.fakes import fake_clickhouse

VISUAL = {"visualize_query", "taxi_dashboard"}


async def names_after_hook() -> set[str]:
    mcp = FastMCP("hook")
    upstream_hook(mcp)
    async with Client(mcp) as client:
        return {t.name for t in await client.list_tools()}


async def test_upstream_hook_loads_visual_tools(monkeypatch):
    monkeypatch.setenv("MCP_MIDDLEWARE_MODULE", "visual_tools")
    monkeypatch.setattr(visual_tools.runner, "default_client", fake_clickhouse())
    assert VISUAL <= await names_after_hook()


@pytest.mark.parametrize("value", [None, ""])
async def test_unset_or_empty_variable_adds_nothing(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("MCP_MIDDLEWARE_MODULE", raising=False)
    else:
        monkeypatch.setenv("MCP_MIDDLEWARE_MODULE", value)
    assert not VISUAL & await names_after_hook()


async def test_hook_sets_server_icon(monkeypatch):
    monkeypatch.setenv("MCP_MIDDLEWARE_MODULE", "visual_tools")
    monkeypatch.setattr(visual_tools.runner, "default_client", fake_clickhouse())
    mcp = FastMCP("hook")
    upstream_hook(mcp)
    async with Client(mcp) as client:
        icons = client.server_info.icons
    assert [i.mime_type for i in icons] == ["image/png"]
    assert icons[0].src.startswith("data:image/png;base64,")
    assert len(icons[0].src) < 10_000  # Claude's limit is about 10 KB


async def test_hook_without_clickhouse_env_still_starts(monkeypatch, caplog):
    for name in ("CLICKHOUSE_HOST", "CLICKHOUSE_USER", "CLICKHOUSE_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MCP_MIDDLEWARE_MODULE", "visual_tools")
    with caplog.at_level(logging.WARNING, logger="visual-tools"):
        names = await names_after_hook()  # upstream's config check raises ValueError; setup must swallow it
    assert "Missing required environment variables" in caplog.text
    assert "visualize_query" in names
    assert "taxi_dashboard" not in names
