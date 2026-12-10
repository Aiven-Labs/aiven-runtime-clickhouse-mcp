import datetime as dt

import pytest

from loader import nyc_taxi as nt
from tests.fakes import FakeResult


class LoaderClient:
    """A stateful fake ClickHouse for the loader: one ordered event log, and counts that move."""

    def __init__(self, loaded=(), trips=0, rolled=0, leftover=0, file_rows=100, drop_inserts=False,
                 drop_view_rows=False, bad=0, file_bad=0):
        self.loaded = list(loaded)
        self.trips, self.rolled, self.leftover = trips, rolled, leftover
        self.file_rows, self.drop_inserts, self.drop_view_rows = file_rows, drop_inserts, drop_view_rows
        self.bad, self.file_bad = bad, file_bad  # trips outside CLEAN_TRIPS: in the table, in each file
        self.rolled_leftover = leftover
        self.events: list[tuple[str, str]] = []
        self.records: list[list] = []
        self.closed = False

    def query(self, sql, settings=None, transport_settings=None):
        self.events.append(("query", sql))
        if sql.startswith("SELECT file FROM"):
            return FakeResult(("file",), [(name,) for name in self.loaded])
        if sql == "SELECT count() FROM nyc_taxi.trips":
            return FakeResult(("c",), [(self.trips,)])
        if sql == "SELECT sum(trips) FROM nyc_taxi.trips_hourly":
            return FakeResult(("s",), [(self.rolled,)])
        if sql == nt.CLEAN_COUNT:
            return FakeResult(("c",), [(self.trips - self.bad,)])
        if sql.startswith("SELECT count() FROM nyc_taxi.trips WHERE toYYYYMM"):
            return FakeResult(("c",), [(self.leftover,)])
        if sql.startswith("SELECT count() FROM s3("):
            return FakeResult(("c",), [(self.file_rows,)])
        raise AssertionError(f"unexpected query: {sql}")

    def command(self, sql):
        self.events.append(("command", sql))
        if "DROP PARTITION" in sql and "nyc_taxi.trips " in sql:
            self.trips -= self.leftover
            self.leftover = 0
        if "DROP PARTITION" in sql and "nyc_taxi.trips_hourly" in sql:
            self.rolled = (self.rolled or 0) - self.rolled_leftover
            self.rolled_leftover = 0
        if sql.startswith("INSERT INTO nyc_taxi.trips (") and not self.drop_inserts:
            self.trips += self.file_rows
            self.bad += self.file_bad
            if not self.drop_view_rows:
                self.rolled = (self.rolled or 0) + self.file_rows - self.file_bad
        if sql.startswith("TRUNCATE TABLE IF EXISTS nyc_taxi.trips_hourly"):
            self.rolled = 0
        if sql == nt.BACKFILL_ROLLUP:
            self.rolled = self.trips - self.bad
        return FakeResult(written_rows=self.file_rows + 7)  # includes rows the view wrote

    def insert(self, table, data, column_names=None, database=None):
        self.events.append(("insert", f"{database}.{table}"))
        assert column_names == ["file", "rows", "loaded_at"]
        self.records.extend(data)

    def close(self):
        self.closed = True


def kinds(client: LoaderClient, prefix: str) -> list[int]:
    return [i for i, (_, sql) in enumerate(client.events) if sql.startswith(prefix)]


def test_load_creates_the_schema_first():
    client = LoaderClient()
    nt.load(client, ["2009-01"], log=lambda line: None)
    assert [sql for kind, sql in client.events if kind == "command"][: len(nt.SCHEMA)] == list(nt.SCHEMA)


def test_load_skips_recorded_files_and_records_source_row_counts():
    client = LoaderClient(loaded=["yellow_tripdata_2009-01.parquet"])
    lines: list[str] = []
    total = nt.load(client, ["2009-01", "2009-02"], log=lines.append)
    assert [sql for _, sql in client.events if sql.startswith("INSERT INTO nyc_taxi.trips (")] == [nt.insert_sql("2009-02")]
    assert [r[:2] for r in client.records] == [["yellow_tripdata_2009-02.parquet", 100]]  # not written_rows (107)
    assert isinstance(client.records[0][2], dt.datetime)
    assert client.records[0][2].tzinfo is not None  # naive values are read as the client's local time
    assert total == 100
    assert lines[0] == "2009-01 skipped (already loaded)"
    assert lines[1] == "2009-02 loading 100 rows..."
    assert lines[2].startswith("2009-02 loaded 100 rows in ")


def test_steps_for_a_new_month_run_in_order():
    client = LoaderClient()
    nt.load(client, ["2009-02"], log=lambda line: None)
    clear = kinds(client, "ALTER TABLE nyc_taxi.trips DROP PARTITION 200902")[0]
    count = kinds(client, "SELECT count() FROM s3(")[0]
    insert = kinds(client, "INSERT INTO nyc_taxi.trips (")[0]
    record = [i for i, (kind, _) in enumerate(client.events) if kind == "insert"][0]
    assert clear < count < insert < record  # record last: a crash before it leaves the month to be redone


def test_an_interrupted_month_is_cleared_and_reported():
    client = LoaderClient(trips=40, rolled=40, leftover=40)
    lines: list[str] = []
    nt.load(client, ["2009-02"], log=lines.append)
    assert "2009-02 cleared 40 rows left by an interrupted run" in lines
    assert [sql for _, sql in client.events if "DROP PARTITION" in sql] == list(nt.clear_month_sql("2009-02"))
    assert client.trips == 100


def test_a_silently_dropped_insert_fails_loudly_and_is_not_recorded():
    client = LoaderClient(drop_inserts=True)
    with pytest.raises(RuntimeError, match="expected 100 new rows in nyc_taxi.trips but found 0"):
        nt.load(client, ["2009-02"], log=lambda line: None)
    assert client.records == []


def test_a_rollup_that_misses_the_insert_fails_loudly_and_is_not_recorded():
    client = LoaderClient(drop_view_rows=True)
    with pytest.raises(RuntimeError, match="expected 100 new trips in nyc_taxi.trips_hourly but found 0"):
        nt.load(client, ["2009-02"], log=lambda line: None)
    assert client.records == []


def test_trips_outside_the_clean_range_are_expected_to_be_missing_from_the_rollup():
    client = LoaderClient(file_bad=3)
    nt.load(client, ["2009-02"], log=lambda line: None)
    assert client.rolled == 97
    assert [r[:2] for r in client.records] == [["yellow_tripdata_2009-02.parquet", 100]]


def test_rebuild_drops_the_view_and_empties_the_rollup_before_the_schema_then_backfills():
    client = LoaderClient(loaded=["yellow_tripdata_2009-01.parquet"], trips=100, rolled=100, bad=3)
    lines: list[str] = []
    nt.load(client, ["2009-01"], log=lines.append, rebuild=True)
    commands = [sql for kind, sql in client.events if kind == "command"]
    assert commands[: len(nt.REBUILD_ROLLUP)] == list(nt.REBUILD_ROLLUP)
    assert commands.index(nt.CREATE_ROLLUP_VIEW) < commands.index(nt.BACKFILL_ROLLUP)
    assert client.rolled == 97
    assert lines[0] == "Rebuilding nyc_taxi.trips_hourly and its materialized view"


def test_trips_loaded_before_the_view_are_backfilled():
    client = LoaderClient(loaded=["yellow_tripdata_2009-01.parquet"], trips=14092413, rolled=None)
    lines: list[str] = []
    nt.load(client, ["2009-01"], log=lines.append)
    commands = [sql for kind, sql in client.events if kind == "command"]
    assert commands.index(nt.BACKFILL_ROLLUP) > commands.index(nt.CREATE_ROLLUP_VIEW)
    assert lines[:2] == [
        "Backfilling nyc_taxi.trips_hourly from 14,092,413 existing trips...",
        "Backfilled nyc_taxi.trips_hourly from 14,092,413 existing trips",
    ]


def test_no_backfill_when_the_rollup_matches_or_both_are_empty():
    for trips, rolled in ((0, 0), (14092413, 14092413)):
        client = LoaderClient(trips=trips, rolled=rolled)
        lines: list[str] = []
        nt.load(client, [], log=lines.append)
        assert nt.BACKFILL_ROLLUP not in [sql for _, sql in client.events]
        assert lines == []


def test_a_rollup_that_disagrees_with_trips_is_reported_with_a_remedy():
    client = LoaderClient(trips=100, rolled=40)
    lines: list[str] = []
    nt.load(client, [], log=lines.append)
    assert nt.BACKFILL_ROLLUP not in [sql for _, sql in client.events]
    assert lines == [
        "Warning: nyc_taxi.trips_hourly counts 40 trips but nyc_taxi.trips has 100 that it should hold. "
        "To rebuild it, run the loader again with NYC_TAXI_REBUILD_ROLLUP=1."
    ]


def test_a_rollup_built_before_the_clean_filter_is_reported():
    client = LoaderClient(trips=100, rolled=100, bad=3)
    lines: list[str] = []
    nt.load(client, [], log=lines.append)
    assert lines[0].startswith("Warning: nyc_taxi.trips_hourly counts 100 trips but nyc_taxi.trips has 97 ")


def test_main_loads_the_default_months_and_closes_the_client(monkeypatch, capsys):
    client = LoaderClient(loaded=[nt.file_name(m) for m in nt.months(nt.DEFAULT_MONTHS)])
    monkeypatch.setattr("loader.connection.admin_client", lambda: client)
    monkeypatch.delenv("NYC_TAXI_MONTHS", raising=False)
    assert nt.main() == 0
    assert client.closed
    out = capsys.readouterr().out
    assert out.count("skipped (already loaded)") == nt.DEFAULT_MONTHS
    assert out.rstrip().endswith("Done: 0 new rows in nyc_taxi.trips")


def test_main_rebuilds_the_rollup_when_asked(monkeypatch):
    client = LoaderClient(trips=100, rolled=100, bad=3)
    monkeypatch.setattr("loader.connection.admin_client", lambda: client)
    monkeypatch.setenv("NYC_TAXI_MONTHS", "1")
    monkeypatch.setenv("NYC_TAXI_REBUILD_ROLLUP", "1")
    assert nt.main() == 0
    assert nt.REBUILD_ROLLUP[0] in [sql for _, sql in client.events]


def test_main_closes_the_client_when_loading_fails(monkeypatch):
    client = LoaderClient(drop_inserts=True)
    monkeypatch.setattr("loader.connection.admin_client", lambda: client)
    monkeypatch.setenv("NYC_TAXI_MONTHS", "1")
    with pytest.raises(RuntimeError):
        nt.main()
    assert client.closed


def test_main_rejects_a_bad_month_setting_with_exit_code_2(monkeypatch, capsys):
    monkeypatch.setattr("loader.connection.admin_client", lambda: pytest.fail("must not connect"))
    monkeypatch.setenv("NYC_TAXI_MONTHS", "99")
    assert nt.main() == 2
    assert "NYC_TAXI_MONTHS must be 1 to 24" in capsys.readouterr().err


def test_main_reports_missing_connection_settings_with_exit_code_2(monkeypatch, capsys):
    for name in ("CLICKHOUSE_HOST", "CLICKHOUSE_USER", "CLICKHOUSE_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NYC_TAXI_MONTHS", "1")
    assert nt.main() == 2
    assert "Missing required environment variables" in capsys.readouterr().err


def test_admin_client_allows_long_loads(monkeypatch):
    seen = {}
    monkeypatch.setattr("clickhouse_connect.get_client", lambda **kwargs: seen.update(kwargs) or "client")
    from loader.connection import LOAD_TIMEOUT_SECONDS, admin_client

    assert admin_client() == "client"
    assert seen["send_receive_timeout"] == LOAD_TIMEOUT_SECONDS == 3600
    assert seen["host"] == "clickhouse.invalid"  # the rest comes from mcp-clickhouse's own config
