"""Which kind of client is calling: one that renders MCP Apps, or a text-only one."""

from __future__ import annotations

from fastmcp import Context
from fastmcp.apps.config import UI_EXTENSION_ID


def renders_apps(ctx: Context) -> bool:
    """Whether the client declared the MCP Apps extension. Client names are no help here:
    claude.ai and Claude Code both report a name starting with claude-code."""
    return ctx.client_supports_extension(UI_EXTENSION_ID)
