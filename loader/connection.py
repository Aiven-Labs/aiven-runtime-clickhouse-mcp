"""Admin connection for the setup scripts, from the same CLICKHOUSE_* variables mcp-clickhouse reads."""

from __future__ import annotations

from typing import Any

# One month's INSERT ... SELECT FROM s3() takes about 12 s on startup-8; allow far more than
# mcp-clickhouse's 300 s default before the client gives up on a large load.
LOAD_TIMEOUT_SECONDS = 3600


def admin_client() -> Any:
    import clickhouse_connect
    from mcp_clickhouse.mcp_env import get_config

    config = {**get_config().get_client_config(), "send_receive_timeout": LOAD_TIMEOUT_SECONDS}
    return clickhouse_connect.get_client(**config)
