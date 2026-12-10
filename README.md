# ClickHouse MCP starter for Aiven Runtime

Run the official [ClickHouse MCP server](https://github.com/ClickHouse/mcp-clickhouse) on **Aiven Runtime** with **Aiven for ClickHouse**. AI assistants such as Claude can then explore your schemas and query your data in plain language. An optional extension shows results as interactive charts and tables, with the rows ClickHouse read and how long it took.

**This is a demo template.** It ships with a loader for public NYC taxi data (up to 340 million trips) and a materialized view that pre-aggregates it. Use it on data you are comfortable showing to everyone who has the token or can sign in. See [Security](#security).

## What starts up

![An MCP client connects over HTTPS to mcp-clickhouse on Aiven Runtime, which checks a bearer token or Google sign-in and offers the ClickHouse tools plus the optional visual tools. The server reads Aiven for ClickHouse over TLS as a read-only user: nyc_taxi.trips holds one row per trip, and a materialized view keeps the nyc_taxi.trips_hourly rollup up to date.](images/architecture.svg)

The server is the upstream `mcp-clickhouse` package, unmodified. The MCP endpoint is `/mcp` (streamable HTTP). `/health` answers without credentials and reports whether the server can reach ClickHouse.

## Deploy on Aiven Runtime

### 1. Create an Aiven for ClickHouse service

Create it in the Aiven Console first; Runtime does not create it for you. A `startup-8` plan (2 vCPU, 8 GB RAM, 100 GB disk) holds the full dataset. Note the service host and its **ClickHouse HTTPS** port from the connection information. The MCP server needs the HTTPS port, not the native-protocol port.

### 2. Load the sample data (optional)

You need [uv](https://docs.astral.sh/uv/). From a clone of this repository, with the service's admin credentials:

```sh
export CLICKHOUSE_HOST=<service-host> CLICKHOUSE_PORT=<https-port> CLICKHOUSE_SECURE=true
export CLICKHOUSE_USER=avnadmin CLICKHOUSE_PASSWORD=<admin-password>
NYC_TAXI_MONTHS=12 uv run --frozen python -m loader.nyc_taxi
```

ClickHouse reads the Parquet files directly from ClickHouse's public dataset bucket, about 12 seconds per month on `startup-8`. After each month the loader checks that the rows arrived in both tables before recording the month as loaded.

The rollup the loader builds leaves out trips with an impossible distance or fare (outside 0 to 100 miles or $0 to $500): 19,647 of the 339,897,217 trips in the 24 files, bad meter or GPS readings that would otherwise add hundreds of millions of miles. `nyc_taxi.trips` keeps them. If you loaded data with an older version of the loader, run it again with `NYC_TAXI_REBUILD_ROLLUP=1` to rebuild the rollup and its view from the trips already loaded; nothing is downloaded again.

| `NYC_TAXI_MONTHS` | Months | Rows | Disk |
| --- | --- | --- | --- |
| `1` | 2009-01 | 14,092,413 | about 0.6 GiB |
| `12` (default) | all of 2009 | 170,896,055 | about 7 GiB |
| `24` (maximum) | 2009 and 2010 | 339,897,217 | about 14 GiB |

Re-running skips months that are already loaded, and clears and reloads a month that was interrupted. After an interrupted load, wait a minute before re-running, so ClickHouse finishes or cancels the old insert first. Nine rows in the 2010-12 file have pickup times in 2011-02; they are kept as published, and because they sit outside that month's partition, reloading an interrupted 2010-12 adds them again. To use your own data instead, skip this step, grant the read-only user access to your database as described in step 3, and change `CLICKHOUSE_DATABASE` in step 4.

### 3. Create the read-only user

With the same admin variables still set:

```sh
export MCP_READONLY_PASSWORD=$(openssl rand -hex 32)
echo "$MCP_READONLY_PASSWORD"   # you need it in step 4
uv run --frozen python -m loader.readonly_user
```

Afterwards `mcp_readonly` has exactly one direct grant, `SELECT` on `nyc_taxi`, and the setting `readonly = 2`, even if it existed before with other settings. Re-running sets the password to the current `MCP_READONLY_PASSWORD`. The database name `nyc_taxi` is fixed in the loader and the dashboard. To serve your own database as well, run this script, then `GRANT SELECT ON <database>.* TO mcp_readonly` yourself; re-running the script revokes that grant again.

### 4. Create the Runtime application

Create a Runtime application from this repository using the **Dockerfile**, with HTTP port **8000** and one replica. One replica, because the server keeps MCP sessions and registered OAuth clients in memory and on local disk. Fill the fields on the deploy screen:

| Variable | Value |
| --- | --- |
| `CLICKHOUSE_HOST` | Service host from step 1. |
| `CLICKHOUSE_PORT` | The ClickHouse **HTTPS** port from step 1. |
| `CLICKHOUSE_USER` | `mcp_readonly` (prefilled). |
| `CLICKHOUSE_PASSWORD` | The password from step 3. Mark it as a secret. |
| `CLICKHOUSE_SECURE` | `true` (prefilled). Must be `true` or `false`. |
| `CLICKHOUSE_DATABASE` | `nyc_taxi` (prefilled). |
| `CLICKHOUSE_MCP_ALLOWED_HOSTS` | The application's public hostname, without `https://`. |
| `CLICKHOUSE_MCP_AUTH_TOKEN` | Output of `openssl rand -hex 32`. Mark it as a secret. For Google sign-in, see [Authentication](#authentication). |
| `MCP_MIDDLEWARE_MODULE` | `visual_tools` (prefilled) to enable the visual tools, or empty for upstream tools only. |

`CLICKHOUSE_HOST`, `CLICKHOUSE_PORT`, `CLICKHOUSE_USER`, `CLICKHOUSE_PASSWORD`, and `CLICKHOUSE_MCP_ALLOWED_HOSTS` are required, and so is one way to authenticate: the token or Google sign-in. If one is empty or invalid, the container stops at once and its log names it.

The application's public hostname is only known after it is created. Put any placeholder such as `pending` in `CLICKHOUSE_MCP_ALLOWED_HOSTS` for the first deploy, then set it to the hostname and redeploy; until then the server answers every MCP request with an error.

**Do not connect the ClickHouse service to the application.** The application's **Connect service** dialog pre-fills exactly these variable names, but it fills them with the service's admin account and the `default` database, replacing `mcp_readonly` and `nyc_taxi`, and its port may not be the HTTPS port the server needs. Set the variables yourself as in the table above.

`taxi_dashboard` is registered when the server starts, and only if `nyc_taxi.trips_hourly` exists and ClickHouse is reachable. If you load data after deploying, or ClickHouse was unreachable at startup (the log says "taxi_dashboard not registered"), redeploy.

The Dockerfile's `HEALTHCHECK` is ignored by OCI-format builds such as Runtime's, so do not rely on it there.

### 5. Connect a client

Claude Code:

```sh
claude mcp add --transport http clickhouse https://<application-url>/mcp \
  --header "Authorization: Bearer <CLICKHOUSE_MCP_AUTH_TOKEN>"
```

Clients that read `mcp.json`:

```json
{
  "mcpServers": {
    "clickhouse": {
      "url": "https://<application-url>/mcp",
      "headers": { "Authorization": "Bearer <CLICKHOUSE_MCP_AUTH_TOKEN>" }
    }
  }
}
```

Then ask, for example: "Which hour of the day has the most taxi trips?" or "Show the taxi dashboard."

## Authentication

### Bearer token (default)

Everyone shares the token in `CLICKHOUSE_MCP_AUTH_TOKEN`. To rotate it, set a new value, redeploy, and update every client.

### Google sign-in

mcp-clickhouse can run the MCP OAuth flow with Google, so each person signs in with their own account. MCP clients that support MCP OAuth discover the login from the server and start it themselves.

1. In the Google Cloud Console, create an OAuth client of type **Web application** with the redirect URI `https://<application-url>/auth/callback`.
2. In Runtime, add these variables and redeploy:

   | Variable | Value |
   | --- | --- |
   | `FASTMCP_SERVER_AUTH` | `fastmcp.server.auth.providers.google.GoogleProvider` |
   | `FASTMCP_SERVER_AUTH_GOOGLE_CLIENT_ID` | The OAuth client ID. |
   | `FASTMCP_SERVER_AUTH_GOOGLE_CLIENT_SECRET` | The client secret. Mark it as a secret. |
   | `FASTMCP_SERVER_AUTH_GOOGLE_BASE_URL` | `https://<application-url>` |
   | `CLICKHOUSE_MCP_ALLOWED_ORIGINS` | `https://<application-url>` |

   The sign-in consent page posts back to the server from the browser. Without `CLICKHOUSE_MCP_ALLOWED_ORIGINS`, the server rejects that request with "Invalid Origin header".

3. Leave `CLICKHOUSE_MCP_AUTH_TOKEN` empty.

The server keeps registered OAuth clients inside the container, so after a redeploy or restart people sign in again.

**Limit sign-in to your Google Workspace.** The server accepts any Google account by default. To allow only your organization, create the OAuth client in a Google Cloud project that belongs to your Workspace organization and set the consent screen's user type to **Internal**. Google then refuses accounts outside the organization. The `hd` parameter alone only pre-selects an account in the picker; it does not enforce anything.

## Visual tools

The optional `visual_tools` extension adds two tools that answer with interactive UIs, built with [Prefab](https://github.com/PrefectHQ/prefab) (`prefab-ui`, by PrefectHQ, Apache-2.0). FastMCP uses Prefab to return [MCP Apps](https://modelcontextprotocol.io/docs/extensions/apps): charts and tables that the client renders inside the conversation.

Clients that render MCP Apps, such as claude.ai, get the interactive UI. Clients that do not, such as Claude Code, get the same results as text: bar charts drawn with block characters and markdown tables. The server tells them apart by whether the client declares the MCP Apps extension when it connects.

- **`visualize_query`**: runs one read-only `SELECT` and shows a bar, line, area, or pie chart (or just a table), a sortable table of up to 5,000 rows, and the rows and bytes ClickHouse read with the query time. That last strip is what makes the speed visible: grouping 340 million raw trips takes 1 to 2 seconds on `startup-8`.
- **`taxi_dashboard`**: headline numbers (trips, trips per day, average fare, average trip length), trips per day by time of day for weekdays against weekends (the morning commute against weekend nightlife), and trips by weekday, with combined statistics, answered from the materialized view described below. Dropdowns filter by month range, payment type, and weekdays or weekends; each change queries ClickHouse again. Narrowing the months cuts the rows read, because the rollup is partitioned by month and ClickHouse skips whole partitions. The model can pass the same filters, for example "dashboard for credit card trips in 2010, weekends only".

**Materialized view.** The loader also creates `nyc_taxi.trips_hourly`, a `SummingMergeTree` rollup by day, hour, and payment type, and a materialized view, `nyc_taxi.trips_hourly_mv`, that adds every inserted batch of trips to it. `taxi_dashboard` reads the rollup. On `startup-8` with 340 million trips, its four queries read 254,452 rows (3.46 MiB) in about 30 ms; the same numbers from the raw table read 1.36 billion rows (15.19 GiB) in about 15 s. To show the difference live, switch the dashboard's **Source** dropdown between *Rollup* and *Raw trips*: the numbers stay the same while "Rows read" and "Query time" change by three orders of magnitude. Or ask the same question twice:

- "Using visualize_query, chart trips by hour of day from nyc_taxi.trips, only for trips with trip_distance between 0 and 100 and fare_amount between 0 and 500."
- "Now chart the same thing from nyc_taxi.trips_hourly (it is pre-aggregated; use sum(trips))."

Compare the "Rows read" and "Query time" tiles. The condition in the first prompt is the one the rollup applies when it is built, so the two charts match exactly; without it, each hour of the raw chart shows several hundred more trips. The dashboard's *Raw trips* source applies it for you. Rows in the rollup may not be merged yet, so always aggregate it with `sum()`. Cash tips are not recorded in this data, so tip rates are meaningful for card payments only. Table comments tell the model all of these.

**How it is added.** mcp-clickhouse loads the module named in `MCP_MIDDLEWARE_MODULE` at startup through its supported extension hook. The upstream server is not forked or patched; with the variable empty, the server is exactly upstream.

**Which clients show the UI.** Claude (claude.ai), Claude Desktop, VS Code GitHub Copilot, Microsoft 365 Copilot, Goose, Postman, MCPJam, and Archestra.AI support MCP Apps. Other clients, including Claude Code, receive a text summary with the same statistics and a preview of the rows.

**Versions.** `prefab-ui` is pinned to 0.21.1 because Prefab is under very active development.

## Security

- **Use the read-only user.** Its only direct grant is `SELECT` on `nyc_taxi` (roles granted to it earlier are kept); ClickHouse also lets every user read some system tables (next point). Every query runs read-only and stops after `CLICKHOUSE_MCP_QUERY_TIMEOUT` (default 30 s): upstream tools cancel it from the server side, and the visual tools also send `readonly` (never below 1) and a matching `max_execution_time`. A query can raise its own limits with a `SETTINGS` clause, so the grants are the hard limit.
- **Use `readonly = 2` for your own users too.** A user whose profile has `readonly = 1` may not change any setting, so the visual tools' `max_execution_time` is skipped for it and only its profile limits apply. If a settings profile constrains `max_execution_time` (for example `max = 10`), set `CLICKHOUSE_MCP_QUERY_TIMEOUT` within that range, or ClickHouse rejects every query.
- **The read-only user can read some ClickHouse system tables**, including `system.query_log`, which holds the text of recent queries from every user. ClickHouse masks passwords in `CREATE USER` and `ALTER USER` statements there. Do not point this template at a service where query text is sensitive.
- **Bearer mode cannot tell users apart.** Give the token only to people who may read the whole database.
- **Google sign-in admits any Google account** unless you use an Internal consent screen.

## Local demo

Requires Docker Compose v2 or `podman compose`, and uv.

1. `cp .env.example .env` and fill each value with `openssl rand -hex 32`.
2. Start ClickHouse, load one month, and create the read-only user:

   ```sh
   set -a; . ./.env; set +a
   docker compose up -d --wait clickhouse
   export CLICKHOUSE_HOST=localhost CLICKHOUSE_PORT=8123 CLICKHOUSE_SECURE=false
   export CLICKHOUSE_USER=admin CLICKHOUSE_PASSWORD="$CLICKHOUSE_ADMIN_PASSWORD"
   NYC_TAXI_MONTHS=1 uv run --frozen python -m loader.nyc_taxi
   uv run --frozen python -m loader.readonly_user
   ```

3. `docker compose up -d --build mcp`, then connect to `http://localhost:8000/mcp` with the token from `.env`.

With Podman, use `podman compose` in place of `docker compose`; `--wait` and the `mcp` service's wait for a healthy ClickHouse both work there, although `podman compose ps` does not print "(healthy)".

`docker compose down` keeps the data. `docker compose down -v` deletes it.

## Tests

```sh
uv run --frozen pytest            # unit tests, no network
uv run --frozen pytest -m smoke   # against the local demo
MCP_URL=https://<application-url> CLICKHOUSE_MCP_AUTH_TOKEN=<deployed token> uv run --frozen pytest -m smoke
```

The smoke tests need the server's bearer token. Locally it comes from `.env`, which mcp-clickhouse loads on import; against a deployment, export that deployment's token explicitly. Against a server using Google sign-in, only the two tests that need no token apply: run them with `-k 'health or rejects'`.

## Upgrade

mcp-clickhouse is pinned to a commit of its `main` branch, because the 0.8.0 release requires a FastMCP version without the OAuth fix that Google sign-in needs. To upgrade, change the URL in `pyproject.toml`, run `uv lock`, and run the tests. When upgrading clickhouse-connect (pinned below 2), also run the smoke tests with a `readonly = 1` user: the visual tools rely on its per-setting `readonly` flag to skip the query timeout for such users.

## License

The template code is licensed under the [MIT License](LICENSE). mcp-clickhouse, Prefab, ClickHouse, and other third-party components retain their own licenses.
