"""Create or update mcp_readonly, the ClickHouse user the MCP server connects as.

After a run, the user has exactly one direct grant, SELECT on the nyc_taxi database, and the
setting readonly = 2, whether or not it existed before. Roles granted to it are not touched.
Re-running sets the password again.

Usage (admin credentials; see README):
    MCP_READONLY_PASSWORD=... uv run --frozen python -m loader.readonly_user
"""

from __future__ import annotations

import logging
import os
import sys

from .nyc_taxi import DATABASE, sql_string

USER = "mcp_readonly"
MIN_PASSWORD_LENGTH = 16


def statements(password: str) -> list[str]:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(
            f"MCP_READONLY_PASSWORD must be at least {MIN_PASSWORD_LENGTH} characters; "
            "generate one with: openssl rand -hex 32"
        )
    secret = sql_string(password)
    # readonly = 2, not 1: a readonly = 1 profile forbids every query setting, including the
    # timeout the MCP server sends. The grant is what keeps the user from writing.
    return [
        f"CREATE USER IF NOT EXISTS {USER} IDENTIFIED WITH sha256_password BY {secret} SETTINGS readonly = 2",
        f"ALTER USER {USER} IDENTIFIED WITH sha256_password BY {secret} SETTINGS readonly = 2",
        f"REVOKE ALL ON *.* FROM {USER}",
        f"GRANT SELECT ON {DATABASE}.* TO {USER}",
    ]


def main() -> int:
    from .connection import admin_client

    # Importing mcp-clickhouse registers its server tools and logs about it; that is noise here.
    logging.getLogger("mcp-clickhouse").setLevel(logging.WARNING)
    try:
        sql = statements(os.environ.get("MCP_READONLY_PASSWORD", ""))
        client = admin_client()
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    try:
        for statement in sql:
            client.command(statement)
    finally:
        client.close()
    print(
        f"{USER} is set up: it can only SELECT from {DATABASE}.*. Give the MCP server "
        f"CLICKHOUSE_USER={USER} and this password as CLICKHOUSE_PASSWORD."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
