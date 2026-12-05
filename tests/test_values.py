import datetime as dt
import ipaddress
import json
import uuid
from decimal import Decimal

import pytest

from visual_tools.values import MAX_SAFE_INTEGER, format_bytes, format_count, format_seconds, to_jsonable


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, None),
        (True, True),
        ("a", "a"),
        (42, 42),
        (MAX_SAFE_INTEGER + 1, str(MAX_SAFE_INTEGER + 1)),
        (1.5, 1.5),
        (float("nan"), None),
        (Decimal("2.50"), 2.5),
        (dt.date(2009, 1, 1), "2009-01-01"),
        (dt.datetime(2009, 1, 1, 8, 30), "2009-01-01T08:30:00"),
        (uuid.UUID(int=1), "00000000-0000-0000-0000-000000000001"),
        (b"ab", "ab"),
        ((1, "x"), [1, "x"]),
        ({1: Decimal("1")}, {"1": 1.0}),
        (False, False),
        (MAX_SAFE_INTEGER, MAX_SAFE_INTEGER),
        (-(MAX_SAFE_INTEGER + 1), str(-(MAX_SAFE_INTEGER + 1))),
        (float("inf"), None),
        (float("-inf"), None),
        (Decimal("12345678901234567890.123456789"), "12345678901234567890.123456789"),
        (Decimal("NaN"), "NaN"),
        (dt.datetime(2009, 1, 1, 8, 30, tzinfo=dt.timezone.utc), "2009-01-01T08:30:00+00:00"),
        (ipaddress.IPv4Address("1.2.3.4"), "1.2.3.4"),
        (ipaddress.IPv6Address("::1"), "::1"),
        (b"ab\x00\x00", "ab"),
        ({dt.datetime(2024, 1, 1): 1, b"k": 2}, {"2024-01-01T00:00:00": 1, "k": 2}),
        ([1, (2, {"a": Decimal("1.5")})], [1, [2, {"a": 1.5}]]),
    ],
)
def test_to_jsonable(value, expected):
    assert to_jsonable(value) == expected


def test_format_count():
    assert format_count(339897217) == "339,897,217"


@pytest.mark.parametrize(
    "n,expected",
    [
        (0, "0 B"),
        (1023, "1023 B"),
        (1024, "1.00 KiB"),
        (1048575, "1.00 MiB"),
        (1024**4 - 1, "1.00 TiB"),
        (512, "512 B"),
        (1536, "1.50 KiB"), (1359588868, "1.27 GiB"), (2 * 1024**4, "2.00 TiB"),
    ],
)
def test_format_bytes(n, expected):
    assert format_bytes(n) == expected


@pytest.mark.parametrize(
    "ns,expected",
    [(1286635861, "1.29 s"), (999_000_000, "999 ms"), (4_000_000, "4.0 ms"), (0, "0.0 ms"), (999_999_999, "1.00 s"), (999_400_000, "999 ms")],
)
def test_format_seconds(ns, expected):
    assert format_seconds(ns) == expected


def test_row_is_strict_json():
    row = {
        "nan": float("nan"),
        "inf": float("inf"),
        "huge": 2**70,
        "dec": Decimal("12345678901234567890.123456789"),
        "decnan": Decimal("NaN"),
        "ts": dt.datetime(2009, 1, 1, 8, 30, tzinfo=dt.timezone.utc),
        "id": uuid.UUID(int=1),
        "fixed": b"ab\x00\x00",
        "ip": ipaddress.IPv6Address("::1"),
        "nested": {dt.datetime(2024, 1, 1): [Decimal("1.5"), float("nan")]},
    }
    json.dumps(to_jsonable(row), allow_nan=False)
