"""Load NYC yellow-cab trips for 2009 to 2010 into ClickHouse.

Each month is one server-side INSERT ... SELECT FROM s3(), so ClickHouse reads the Parquet
files from ClickHouse's public dataset bucket itself. Loaded files are recorded in
nyc_taxi._loaded_files, so a re-run skips them. A month that was interrupted is cleared and
loaded again.

Usage (admin credentials; see README):
    NYC_TAXI_MONTHS=12 uv run --frozen python -m loader.nyc_taxi
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import sys
import time
from typing import Any, Callable

BUCKET = "https://datasets-documentation.s3.eu-west-3.amazonaws.com/nyc-taxi/parquet"
# The name is fixed: visual_tools/dashboard.py, the Dockerfile's CLICKHOUSE_DATABASE default, and
# the tests all use nyc_taxi too.
DATABASE = "nyc_taxi"
FIRST_YEAR = 2009
MAX_MONTHS = 24
DEFAULT_MONTHS = 12

TARGET_COLUMNS = (
    "vendor", "pickup_datetime", "dropoff_datetime", "passenger_count", "trip_distance",
    "pickup_longitude", "pickup_latitude", "dropoff_longitude", "dropoff_latitude", "payment_type",
    "fare_amount", "surcharge", "mta_tax", "tip_amount", "tolls_amount", "total_amount",
)

# Same meaning and order in both years; only the names differ. Columns are always selected by
# name: 2010-02 and 2010-03 also carry an extra __index_level_0__ column.
SOURCE_COLUMNS = {
    2009: dict(zip(TARGET_COLUMNS, (
        "vendor_name", "Trip_Pickup_DateTime", "Trip_Dropoff_DateTime", "Passenger_Count", "Trip_Distance",
        "Start_Lon", "Start_Lat", "End_Lon", "End_Lat", "Payment_Type",
        "Fare_Amt", "surcharge", "mta_tax", "Tip_Amt", "Tolls_Amt", "Total_Amt",
    ))),
    2010: dict(zip(TARGET_COLUMNS, (
        "vendor_id", "pickup_datetime", "dropoff_datetime", "passenger_count", "trip_distance",
        "pickup_longitude", "pickup_latitude", "dropoff_longitude", "dropoff_latitude", "payment_type",
        "fare_amount", "surcharge", "mta_tax", "tip_amount", "tolls_amount", "total_amount",
    ))),
}

# 2009 mixes case ("CASH", "Cash"); 2010 uses codes, some with a trailing space ("No ", "NA ").
# Codes are compared after lower(trimBoth(...)); anything else becomes 'unknown'.
PAYMENT_CODES = {
    "cash": ("cash", "csh", "cas"),
    "credit": ("credit", "crd", "cre"),
    "no_charge": ("no charge", "noc", "no"),
    "dispute": ("dispute", "dis"),
}
PAYMENT_ENUM = "Enum8('unknown' = 0, 'cash' = 1, 'credit' = 2, 'no_charge' = 3, 'dispute' = 4)"


def sql_string(value: str) -> str:
    """A ClickHouse string literal."""
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


CREATE_DATABASE = f"CREATE DATABASE IF NOT EXISTS {DATABASE}"

# CREATE ... IF NOT EXISTS never alters an existing table. To change a schema below, drop the
# nyc_taxi database and load again.
CREATE_TRIPS = f"""CREATE TABLE IF NOT EXISTS {DATABASE}.trips (
    vendor LowCardinality(String),
    pickup_datetime DateTime,
    dropoff_datetime DateTime,
    passenger_count UInt8,
    trip_distance Float32,
    pickup_longitude Float64,
    pickup_latitude Float64,
    dropoff_longitude Float64,
    dropoff_latitude Float64,
    payment_type {PAYMENT_ENUM},
    fare_amount Float32,
    surcharge Float32,
    mta_tax Float32,
    tip_amount Float32,
    tolls_amount Float32,
    total_amount Float32
) ENGINE = MergeTree
PARTITION BY toYYYYMM(pickup_datetime)
ORDER BY pickup_datetime"""

CREATE_LOADED_FILES = (
    f"CREATE TABLE IF NOT EXISTS {DATABASE}._loaded_files "
    "(file String, rows UInt64, loaded_at DateTime DEFAULT now()) ENGINE = MergeTree ORDER BY file"
)

# Hourly rollup for the dashboard. SummingMergeTree adds up the numeric columns outside the key
# when it merges parts, so readers must still aggregate with sum(). Partitioned like trips, so an
# interrupted month can be cleared from both.
ROLLUP_TABLE = f"{DATABASE}.trips_hourly"

CREATE_ROLLUP = f"""CREATE TABLE IF NOT EXISTS {ROLLUP_TABLE} (
    day Date,
    hour UInt8,
    payment_type {PAYMENT_ENUM},
    trips UInt64,
    passenger_count UInt64,
    trip_distance Float64,
    fare_amount Float64,
    tip_amount Float64,
    total_amount Float64
) ENGINE = SummingMergeTree
PARTITION BY toYYYYMM(day)
ORDER BY (day, hour, payment_type)"""

# Trips with an impossible distance or fare: about 20,000 of the 340 million in 2009 to 2010, bad
# meter or GPS readings that add hundreds of millions of miles between them and swamp every
# average. The rollup leaves them out and nyc_taxi.trips keeps them; the dashboard applies the
# same condition to the raw table, so both of its sources agree.
def clean_trips(table: str = "") -> str:
    """The condition, with its columns qualified by `table` when given."""
    prefix = f"{table}." if table else ""
    return f"{prefix}trip_distance BETWEEN 0 AND 100 AND {prefix}fare_amount BETWEEN 0 AND 500"


CLEAN_TRIPS = clean_trips()

# The WHERE qualifies its columns: unqualified, ClickHouse reads trip_distance and fare_amount as
# the sum() aliases in the SELECT list and rejects an aggregate in WHERE (checked with chDB).
ROLLUP_SELECT = f"""SELECT toDate(pickup_datetime) AS day, toHour(pickup_datetime) AS hour, payment_type,
    count() AS trips, sum(passenger_count) AS passenger_count, sum(trip_distance) AS trip_distance,
    sum(fare_amount) AS fare_amount, sum(tip_amount) AS tip_amount, sum(total_amount) AS total_amount
FROM {DATABASE}.trips
WHERE {clean_trips("trips")}
GROUP BY day, hour, payment_type"""

# Runs on every insert into trips, so it must exist before the first month is loaded.
CREATE_ROLLUP_VIEW = f"CREATE MATERIALIZED VIEW IF NOT EXISTS {DATABASE}.trips_hourly_mv TO {ROLLUP_TABLE} AS\n{ROLLUP_SELECT}"

# For trips loaded before the view existed.
BACKFILL_ROLLUP = f"INSERT INTO {ROLLUP_TABLE}\n{ROLLUP_SELECT}"

# The trips the rollup should hold.
CLEAN_COUNT = f"SELECT countIf({CLEAN_TRIPS}) FROM {DATABASE}.trips"

# Run before the schema when NYC_TAXI_REBUILD_ROLLUP=1. CREATE ... IF NOT EXISTS never replaces a
# view, so this is how a rollup built by an older loader picks up a new ROLLUP_SELECT: the schema
# then creates the view again, and the backfill refills the empty rollup.
REBUILD_ROLLUP = (
    f"DROP VIEW IF EXISTS {DATABASE}.trips_hourly_mv",
    f"TRUNCATE TABLE IF EXISTS {ROLLUP_TABLE}",
)

# mcp-clickhouse's list_tables returns table comments, so these steer the model to the rollup and
# to sum(). Set on every run, so tables created by an older loader get them too.
TRIPS_COMMENT = (
    "NYC yellow-cab trips, one row per trip, including about 20,000 with an impossible distance or "
    f"fare. For counts and sums by day, hour or payment_type, {ROLLUP_TABLE} answers far faster. It "
    f"leaves those trips out, so to compare a result with it, add WHERE {CLEAN_TRIPS}."
)
ROLLUP_COMMENT = (
    f"Hourly rollup of {DATABASE}.trips by day, hour and payment_type, kept up to date by the "
    f"materialized view {DATABASE}.trips_hourly_mv. Rows with the same key may not be merged yet, so "
    "always aggregate with sum(), for example sum(trips); averages are sum(x) / sum(trips). "
    f"It leaves out trips with an impossible distance or fare (it holds only {CLEAN_TRIPS}), "
    "so its totals are slightly lower than counts of the raw table. "
    "Cash tips are not recorded, so compute tip rates as sum(tip_amount) / sum(fare_amount) "
    "for payment_type = 'credit'."
)
SET_COMMENTS = (
    f"ALTER TABLE {DATABASE}.trips MODIFY COMMENT {sql_string(TRIPS_COMMENT)}",
    f"ALTER TABLE {ROLLUP_TABLE} MODIFY COMMENT {sql_string(ROLLUP_COMMENT)}",
)

SCHEMA = (CREATE_DATABASE, CREATE_TRIPS, CREATE_ROLLUP, CREATE_ROLLUP_VIEW, CREATE_LOADED_FILES, *SET_COMMENTS)


def months(setting: int | str) -> list[str]:
    try:
        count = int(setting)
    except (TypeError, ValueError):
        count = 0
    if not 1 <= count <= MAX_MONTHS:
        raise ValueError(f"NYC_TAXI_MONTHS must be 1 to {MAX_MONTHS}; got {setting!r}.")
    return [f"{FIRST_YEAR + i // 12}-{i % 12 + 1:02d}" for i in range(count)]


def file_name(month: str) -> str:
    return f"yellow_tripdata_{month}.parquet"


def file_url(month: str) -> str:
    return f"{BUCKET}/{file_name(month)}"


def payment_expr(column: str) -> str:
    value = f"lower(trimBoth({column}))"
    branches = ", ".join(
        f"{value} IN ({', '.join(sql_string(code) for code in codes)}), '{name}'"
        for name, codes in PAYMENT_CODES.items()
    )
    return f"multiIf({branches}, 'unknown')"


def _expression(target: str, source: str) -> str:
    if target == "vendor":
        return f"ifNull({source}, '')"
    if target in ("pickup_datetime", "dropoff_datetime"):
        return f"parseDateTimeBestEffort({source})"
    if target == "passenger_count":
        return f"toUInt8(greatest(0, least(255, ifNull({source}, 0))))"
    if target == "payment_type":
        return payment_expr(source)
    return f"ifNull({source}, 0)"


def select_list(year: int) -> str:
    columns = SOURCE_COLUMNS[year]
    return ",\n    ".join(_expression(target, columns[target]) for target in TARGET_COLUMNS)


def insert_sql(month: str) -> str:
    year = int(month[:4])
    return (
        f"INSERT INTO {DATABASE}.trips ({', '.join(TARGET_COLUMNS)})\n"
        f"SELECT\n    {select_list(year)}\n"
        f"FROM s3('{file_url(month)}', 'Parquet')"
    )


def count_sql(month: str) -> str:
    """Rows in one source file. Read from the file because an INSERT's written_rows also counts rows
    the materialized view writes."""
    return f"SELECT count() FROM s3('{file_url(month)}', 'Parquet')"


def clear_month_sql(month: str) -> tuple[str, str]:
    """Remove a month that was interrupted part-way, from trips and from the rollup.

    Each 2009 to 2010 file holds only its own month (checked for all 24 files), so this removes
    exactly that file's rows. 2010-12 also has 9 rows dated 2011-02, which this does not touch.
    """
    partition = month.replace("-", "")
    return (
        f"ALTER TABLE {DATABASE}.trips DROP PARTITION {partition}",
        f"ALTER TABLE {ROLLUP_TABLE} DROP PARTITION {partition}",
    )


def loaded_files(client: Any) -> set[str]:
    return {row[0] for row in client.query(f"SELECT file FROM {DATABASE}._loaded_files").result_rows}


def _count(client: Any, sql: str) -> int:
    return int(client.query(sql).result_rows[0][0] or 0)


def trips_in_month(month: str) -> str:
    return f"SELECT count() FROM {DATABASE}.trips WHERE toYYYYMM(pickup_datetime) = {month.replace('-', '')}"


def backfill_rollup(client: Any, log: Callable[[str], None] = print) -> None:
    """Fill the rollup from trips loaded before the materialized view existed."""
    trips = _count(client, CLEAN_COUNT)
    rolled = _count(client, f"SELECT sum(trips) FROM {ROLLUP_TABLE}")
    if trips and not rolled:
        log(f"Backfilling {ROLLUP_TABLE} from {trips:,} existing trips...")
        client.command(BACKFILL_ROLLUP)
        log(f"Backfilled {ROLLUP_TABLE} from {trips:,} existing trips")
    elif trips != rolled:
        log(
            f"Warning: {ROLLUP_TABLE} counts {rolled:,} trips but {DATABASE}.trips has {trips:,} that it should hold. "
            "To rebuild it, run the loader again with NYC_TAXI_REBUILD_ROLLUP=1."
        )


def load(client: Any, month_list: list[str], log: Callable[[str], None] = print, rebuild: bool = False) -> int:
    if rebuild:
        log(f"Rebuilding {ROLLUP_TABLE} and its materialized view")
        for statement in REBUILD_ROLLUP:
            client.command(statement)
    for statement in SCHEMA:
        client.command(statement)
    backfill_rollup(client, log)
    done = loaded_files(client)
    total = 0
    for month in month_list:
        name = file_name(month)
        if name in done:
            log(f"{month} skipped (already loaded)")
            continue
        start = time.monotonic()
        # Clear anything an interrupted run left for this month, so it is not counted twice.
        leftover = _count(client, trips_in_month(month))
        for statement in clear_month_sql(month):
            client.command(statement)
        if leftover:
            log(f"{month} cleared {leftover:,} rows left by an interrupted run")
        rows = _count(client, count_sql(month))
        before = _count(client, f"SELECT count() FROM {DATABASE}.trips")
        rolled_before = _count(client, f"SELECT sum(trips) FROM {ROLLUP_TABLE}")
        # Counted over the whole table, not the month: 2010-12 also holds 9 trips dated 2011-02.
        clean_before = _count(client, CLEAN_COUNT)
        log(f"{month} loading {rows:,} rows...")
        client.command(insert_sql(month))
        added = _count(client, f"SELECT count() FROM {DATABASE}.trips") - before
        if added != rows:
            raise RuntimeError(
                f"{month}: expected {rows:,} new rows in {DATABASE}.trips but found {added:,}. "
                "The month is not recorded, so the next run clears and loads it again."
            )
        rolled_added = _count(client, f"SELECT sum(trips) FROM {ROLLUP_TABLE}") - rolled_before
        clean = _count(client, CLEAN_COUNT) - clean_before
        if rolled_added != clean:
            raise RuntimeError(
                f"{month}: expected {clean:,} new trips in {ROLLUP_TABLE} but found {rolled_added:,}. "
                "The month is not recorded, so the next run clears and loads it again."
            )
        # loaded_at is sent explicitly: replicated tables drop an inserted block identical to a recent
        # one, which a repeated (file, rows) record would otherwise be.
        loaded_at = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        client.insert(
            "_loaded_files", [[name, rows, loaded_at]], column_names=["file", "rows", "loaded_at"], database=DATABASE
        )
        total += rows
        log(f"{month} loaded {rows:,} rows in {time.monotonic() - start:.0f} s")
    return total


def main() -> int:
    from .connection import admin_client

    # Importing mcp-clickhouse registers its server tools and logs about it; that is noise here.
    logging.getLogger("mcp-clickhouse").setLevel(logging.WARNING)
    try:
        month_list = months(os.environ.get("NYC_TAXI_MONTHS", str(DEFAULT_MONTHS)))
        client = admin_client()
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    try:
        total = load(client, month_list, rebuild=os.environ.get("NYC_TAXI_REBUILD_ROLLUP") == "1")
    finally:
        client.close()
    print(f"Done: {total:,} new rows in {DATABASE}.trips")
    return 0


if __name__ == "__main__":
    sys.exit(main())
