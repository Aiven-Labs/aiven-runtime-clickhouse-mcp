"""Convert ClickHouse values to JSON-safe values, and format query statistics."""

from __future__ import annotations

import datetime as dt
import math
import uuid
from decimal import Decimal
from typing import Any

# Integers beyond this lose precision in JavaScript, so they are sent as strings,
# as mcp-clickhouse does for its own tool results.
MAX_SAFE_INTEGER = 9_007_199_254_740_991


def to_jsonable(value: Any) -> Any:
    """Convert a ClickHouse value to a strict-JSON-safe value.

    The result never contains NaN or Infinity. Ints beyond 2**53-1 and Decimals
    a float cannot hold exactly become strings; non-finite floats become None.
    Datetimes, dates and times become ISO 8601. Bytes are decoded as UTF-8 with
    NUL padding removed. Lists, tuples and dicts are converted recursively, with
    dict keys as strings. Anything else (for example IP addresses) becomes
    str(value).
    """
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value if abs(value) <= MAX_SAFE_INTEGER else str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Decimal):
        f = float(value)
        return f if math.isfinite(f) and Decimal(repr(f)) == value else str(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, bytes):
        return value.rstrip(b"\x00").decode("utf-8", errors="replace")
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {_key(k): to_jsonable(v) for k, v in value.items()}
    return str(value)


def _key(k: Any) -> str:
    key = to_jsonable(k)
    return key if isinstance(key, str) else str(key)


def format_count(n: int) -> str:
    return f"{n:,}"


def format_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    size = float(n)
    for unit in ("KiB", "MiB", "GiB"):
        size /= 1024
        if round(size, 2) < 1024:
            return f"{size:.2f} {unit}"
    size /= 1024
    return f"{size:.2f} TiB"


def format_seconds(elapsed_ns: int) -> str:
    ms = elapsed_ns / 1e6
    if round(ms) >= 1000:
        return f"{elapsed_ns / 1e9:.2f} s"
    return f"{ms:.0f} ms" if ms >= 10 else f"{ms:.1f} ms"
