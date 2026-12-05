#!/bin/sh
# Fail fast, with a clear message, on deploy-screen fields left empty or invalid. mcp-clickhouse reads
# an empty CLICKHOUSE_PORT as a port number and fails much later with "invalid literal for int()",
# and treats any CLICKHOUSE_SECURE other than "true" as plain HTTP.
set -eu

missing=""
value=""
for name in CLICKHOUSE_HOST CLICKHOUSE_PORT CLICKHOUSE_USER CLICKHOUSE_PASSWORD CLICKHOUSE_MCP_ALLOWED_HOSTS; do
    eval "value=\${$name:-}"
    [ -n "$(printf %s "$value" | tr -d '[:space:]')" ] || missing="$missing $name"
done
if [ -n "$missing" ]; then
    echo "Set these variables before starting (see README, \"Deploy on Aiven Runtime\"):$missing" >&2
    exit 2
fi

case "$(printf %s "${CLICKHOUSE_SECURE:-}" | tr '[:upper:]' '[:lower:]')" in
    true | false) ;;
    *)
        echo "CLICKHOUSE_SECURE must be true or false; got '${CLICKHOUSE_SECURE:-}'." >&2
        exit 2
        ;;
esac

if [ -z "${CLICKHOUSE_MCP_AUTH_TOKEN:-}" ] && [ -z "${FASTMCP_SERVER_AUTH:-}" ] &&
    [ "${CLICKHOUSE_MCP_AUTH_DISABLED:-}" != "true" ]; then
    echo "Set CLICKHOUSE_MCP_AUTH_TOKEN, or FASTMCP_SERVER_AUTH for Google sign-in (see README, \"Authentication\")." >&2
    exit 2
fi

# Fixed server settings. They are not ENV lines because Aiven Runtime shows every ENV line as a
# field on its deploy screen.
export CLICKHOUSE_MCP_SERVER_TRANSPORT=http CLICKHOUSE_MCP_BIND_HOST=0.0.0.0 CLICKHOUSE_MCP_BIND_PORT=8000
export PYTHONPATH=/app
exec /app/.venv/bin/mcp-clickhouse "$@"
