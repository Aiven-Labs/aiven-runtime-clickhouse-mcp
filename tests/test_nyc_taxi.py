import re

import pytest

from loader import nyc_taxi as nt


def test_months_default_is_all_of_2009():
    assert nt.months(nt.DEFAULT_MONTHS) == [f"2009-{m:02d}" for m in range(1, 13)]


def test_months_cross_into_2010_and_stop_at_24():
    assert nt.months("14")[-2:] == ["2010-01", "2010-02"]
    assert nt.months(24)[-1] == "2010-12"
    assert len(nt.months(24)) == 24


@pytest.mark.parametrize("bad", [0, 25, -1, "abc", ""])
def test_months_rejects_bad_settings(bad):
    with pytest.raises(ValueError, match="1 to 24"):
        nt.months(bad)


def test_file_url():
    assert nt.file_url("2009-03") == (
        "https://datasets-documentation.s3.eu-west-3.amazonaws.com/nyc-taxi/parquet/yellow_tripdata_2009-03.parquet"
    )


def test_sql_string_escapes_quotes_and_backslashes():
    assert nt.sql_string("it's\\x") == "'it\\'s\\\\x'"


# The source-to-target mapping that loaded all 24 files on 2026-12-05. Pinned per target, so a swap
# (for example fare and tip) fails here instead of producing wrong numbers.
EXPECTED_SOURCES = {
    2009: {
        "vendor": "vendor_name", "pickup_datetime": "Trip_Pickup_DateTime",
        "dropoff_datetime": "Trip_Dropoff_DateTime", "passenger_count": "Passenger_Count",
        "trip_distance": "Trip_Distance", "pickup_longitude": "Start_Lon", "pickup_latitude": "Start_Lat",
        "dropoff_longitude": "End_Lon", "dropoff_latitude": "End_Lat", "payment_type": "Payment_Type",
        "fare_amount": "Fare_Amt", "surcharge": "surcharge", "mta_tax": "mta_tax", "tip_amount": "Tip_Amt",
        "tolls_amount": "Tolls_Amt", "total_amount": "Total_Amt",
    },
    2010: {
        "vendor": "vendor_id", "pickup_datetime": "pickup_datetime", "dropoff_datetime": "dropoff_datetime",
        "passenger_count": "passenger_count", "trip_distance": "trip_distance",
        "pickup_longitude": "pickup_longitude", "pickup_latitude": "pickup_latitude",
        "dropoff_longitude": "dropoff_longitude", "dropoff_latitude": "dropoff_latitude",
        "payment_type": "payment_type", "fare_amount": "fare_amount", "surcharge": "surcharge",
        "mta_tax": "mta_tax", "tip_amount": "tip_amount", "tolls_amount": "tolls_amount",
        "total_amount": "total_amount",
    },
}


@pytest.mark.parametrize("year", [2009, 2010])
def test_each_target_column_reads_the_right_source_column(year):
    assert nt.SOURCE_COLUMNS[year] == EXPECTED_SOURCES[year]
    assert tuple(nt.SOURCE_COLUMNS[year]) == nt.TARGET_COLUMNS


def test_insert_sql_2009_is_exactly_what_was_loaded():
    pay = "lower(trimBoth(Payment_Type))"
    assert nt.insert_sql("2009-01") == (
        "INSERT INTO nyc_taxi.trips (" + ", ".join(nt.TARGET_COLUMNS) + ")\n"
        "SELECT\n"
        "    ifNull(vendor_name, ''),\n"
        "    parseDateTimeBestEffort(Trip_Pickup_DateTime),\n"
        "    parseDateTimeBestEffort(Trip_Dropoff_DateTime),\n"
        "    toUInt8(greatest(0, least(255, ifNull(Passenger_Count, 0)))),\n"
        "    ifNull(Trip_Distance, 0),\n"
        "    ifNull(Start_Lon, 0),\n"
        "    ifNull(Start_Lat, 0),\n"
        "    ifNull(End_Lon, 0),\n"
        "    ifNull(End_Lat, 0),\n"
        f"    multiIf({pay} IN ('cash', 'csh', 'cas'), 'cash', {pay} IN ('credit', 'crd', 'cre'), 'credit', "
        f"{pay} IN ('no charge', 'noc', 'no'), 'no_charge', {pay} IN ('dispute', 'dis'), 'dispute', 'unknown'),\n"
        "    ifNull(Fare_Amt, 0),\n"
        "    ifNull(surcharge, 0),\n"
        "    ifNull(mta_tax, 0),\n"
        "    ifNull(Tip_Amt, 0),\n"
        "    ifNull(Tolls_Amt, 0),\n"
        "    ifNull(Total_Amt, 0)\n"
        f"FROM s3('{nt.file_url('2009-01')}', 'Parquet')"
    )


def test_insert_sql_2010_uses_2010_names():
    sql = nt.insert_sql("2010-02")
    assert "ifNull(vendor_id, '')" in sql
    assert "parseDateTimeBestEffort(pickup_datetime)" in sql
    assert "lower(trimBoth(payment_type))" in sql
    assert f"FROM s3('{nt.file_url('2010-02')}', 'Parquet')" in sql


@pytest.mark.parametrize(
    "bucket,branch",
    [
        ("cash", "IN ('cash', 'csh', 'cas'), 'cash'"),
        ("credit", "IN ('credit', 'crd', 'cre'), 'credit'"),
        ("no_charge", "IN ('no charge', 'noc', 'no'), 'no_charge'"),
        ("dispute", "IN ('dispute', 'dis'), 'dispute'"),
    ],
)
def test_each_payment_bucket_has_its_codes(bucket, branch):
    assert branch in nt.payment_expr("payment_type")


def test_payment_codes_are_normalised_unique_and_match_the_enum():
    codes = [code for group in nt.PAYMENT_CODES.values() for code in group]
    assert all(code == code.lower().strip() for code in codes)
    assert len(codes) == len(set(codes))
    labels = set(re.findall(r"'([a-z_]+)' = \d", nt.PAYMENT_ENUM))
    assert labels == set(nt.PAYMENT_CODES) | {"unknown"}
    assert nt.payment_expr("p").endswith("'unknown')")


def test_count_sql_reads_the_source_file():
    assert nt.count_sql("2009-01") == f"SELECT count() FROM s3('{nt.file_url('2009-01')}', 'Parquet')"


def test_clear_month_sql_drops_that_month_from_trips_and_the_rollup():
    assert nt.clear_month_sql("2009-03") == (
        "ALTER TABLE nyc_taxi.trips DROP PARTITION 200903",
        "ALTER TABLE nyc_taxi.trips_hourly DROP PARTITION 200903",
    )


def test_rollup_is_a_partitioned_summing_table_filled_by_a_view_on_trips():
    assert "ENGINE = SummingMergeTree" in nt.CREATE_ROLLUP
    assert "PARTITION BY toYYYYMM(day)" in nt.CREATE_ROLLUP
    assert "ORDER BY (day, hour, payment_type)" in nt.CREATE_ROLLUP
    for column in ("trips", "passenger_count", "trip_distance", "fare_amount", "tip_amount", "total_amount"):
        assert f"AS {column}" in nt.ROLLUP_SELECT
    assert nt.CREATE_ROLLUP_VIEW == (
        "CREATE MATERIALIZED VIEW IF NOT EXISTS nyc_taxi.trips_hourly_mv TO nyc_taxi.trips_hourly AS\n"
        + nt.ROLLUP_SELECT
    )
    assert nt.BACKFILL_ROLLUP == f"INSERT INTO nyc_taxi.trips_hourly\n{nt.ROLLUP_SELECT}"
    assert nt.PAYMENT_ENUM in nt.CREATE_TRIPS and nt.PAYMENT_ENUM in nt.CREATE_ROLLUP


def test_rollup_leaves_out_trips_with_impossible_distances_or_fares():
    assert nt.CLEAN_TRIPS == "trip_distance BETWEEN 0 AND 100 AND fare_amount BETWEEN 0 AND 500"
    assert "WHERE trips.trip_distance BETWEEN 0 AND 100 AND trips.fare_amount BETWEEN 0 AND 500\nGROUP BY" in nt.ROLLUP_SELECT
    assert nt.REBUILD_ROLLUP == (
        "DROP VIEW IF EXISTS nyc_taxi.trips_hourly_mv",
        "TRUNCATE TABLE IF EXISTS nyc_taxi.trips_hourly",
    )
    assert "trip_distance BETWEEN 0 AND 100" in nt.ROLLUP_COMMENT


def test_schema_creates_the_database_first_and_the_view_after_its_tables():
    assert nt.SCHEMA[0] == nt.CREATE_DATABASE
    assert nt.SCHEMA.index(nt.CREATE_TRIPS) < nt.SCHEMA.index(nt.CREATE_ROLLUP) < nt.SCHEMA.index(nt.CREATE_ROLLUP_VIEW)
    assert nt.SCHEMA[-2:] == nt.SET_COMMENTS


def test_table_comments_steer_the_model_and_are_escaped():
    assert "nyc_taxi.trips_hourly" in nt.TRIPS_COMMENT
    assert f"add WHERE {nt.CLEAN_TRIPS}" in nt.TRIPS_COMMENT  # or raw counts look like lost rollup rows
    assert "always aggregate with sum()" in nt.ROLLUP_COMMENT
    assert "payment_type = 'credit'" in nt.ROLLUP_COMMENT
    assert nt.SET_COMMENTS[1] == f"ALTER TABLE nyc_taxi.trips_hourly MODIFY COMMENT {nt.sql_string(nt.ROLLUP_COMMENT)}"
    assert "\\'credit\\'" in nt.SET_COMMENTS[1]
