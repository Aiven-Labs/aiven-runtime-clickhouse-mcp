import pytest
from mcp_clickhouse import mcp_env


@pytest.fixture(autouse=True)
def clickhouse_env(monkeypatch):
    """Upstream's settings helpers read these. No test connects to ClickHouse."""
    monkeypatch.setenv("CLICKHOUSE_HOST", "clickhouse.invalid")
    monkeypatch.setenv("CLICKHOUSE_USER", "test")
    monkeypatch.setenv("CLICKHOUSE_PASSWORD", "test")
    monkeypatch.delenv("CLICKHOUSE_ALLOW_WRITE_ACCESS", raising=False)
    monkeypatch.delenv("CLICKHOUSE_MCP_QUERY_TIMEOUT", raising=False)
    # Upstream caches its config on first use, so rebuild it for every test.
    monkeypatch.setattr(mcp_env, "_CONFIG_INSTANCE", None)
    monkeypatch.setattr(mcp_env, "_MCP_CONFIG_INSTANCE", None)
