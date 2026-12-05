FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

WORKDIR /app
COPY pyproject.toml uv.lock ./
# The app user needs a home directory: FastMCP's OAuth proxy (Google sign-in) keeps its client store under $HOME.
RUN pip install --no-cache-dir uv==0.13.13 \
    && UV_PYTHON_DOWNLOADS=0 uv sync --frozen --no-dev --no-cache \
    && pip uninstall --yes uv \
    && useradd --system --create-home app
COPY visual_tools ./visual_tools
COPY entrypoint.sh ./entrypoint.sh
RUN chmod 755 entrypoint.sh && /app/.venv/bin/python -m compileall -q visual_tools

# Runtime shows every ENV line as a field on the deploy screen, so these are only the values a
# deployer fills or may change. Set MCP_MIDDLEWARE_MODULE to "" to run upstream tools only.
# Fixed server settings are in entrypoint.sh, which also stops with a clear message if a required
# field is empty. Add no PATH line: it would hide the base image's value.
ENV CLICKHOUSE_HOST="" CLICKHOUSE_PORT="" CLICKHOUSE_USER="mcp_readonly" CLICKHOUSE_PASSWORD="" \
    CLICKHOUSE_SECURE="true" CLICKHOUSE_DATABASE="nyc_taxi" CLICKHOUSE_MCP_ALLOWED_HOSTS="" \
    CLICKHOUSE_MCP_AUTH_TOKEN="" MCP_MIDDLEWARE_MODULE="visual_tools"
USER app
EXPOSE 8000
# Used by Docker; OCI-format builds (Podman's default) ignore it. /health also reports unhealthy
# while ClickHouse is unreachable, so a wrong CLICKHOUSE_HOST shows up as an unhealthy container.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD /app/.venv/bin/python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"
ENTRYPOINT ["/app/entrypoint.sh"]
