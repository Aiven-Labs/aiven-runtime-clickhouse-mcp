import logging

import pytest

from tests.fakes import FakeClient, FakeResult
from visual_tools.runner import QueryStats, limited, run_select


def test_limited_wraps_and_strips_trailing_semicolon():
    assert limited("  SELECT 1;  ", 10) == "SELECT * FROM (\nSELECT 1\n) LIMIT 11"


def test_limited_rejects_empty_query():
    with pytest.raises(ValueError, match="empty"):
        limited(" ; ", 10)


def test_stats_from_summary_and_addition():
    stats = QueryStats.from_summary({"read_rows": "10", "read_bytes": "20", "elapsed_ns": "30"})
    assert stats == QueryStats(10, 20, 30)
    assert stats + stats == QueryStats(20, 40, 60)
    assert QueryStats.from_summary(None) == QueryStats()


def test_run_select_returns_rows_and_stats_and_closes_client():
    client = FakeClient(lambda sql: FakeResult(("hour", "trips"), [(0, 13437340), (1, 9978646)]))
    out = run_select("SELECT 1", max_rows=10, client_factory=lambda: client)
    assert out.columns == ["hour", "trips"]
    assert out.rows[0] == {"hour": 0, "trips": 13437340}
    assert out.stats == QueryStats(339897217, 1359588868, 1286635861)
    assert out.truncated is False
    assert client.closed
    # Stats are only final once the query has ended.
    assert client.transport_settings == [{"wait_end_of_query": "1"}]


def test_run_select_marks_truncation():
    client = FakeClient(lambda sql: FakeResult(("n",), [(i,) for i in range(4)]))
    out = run_select("SELECT n", max_rows=3, client_factory=lambda: client)
    assert [r["n"] for r in out.rows] == [0, 1, 2]
    assert out.truncated is True
    assert client.queries == [limited("SELECT n", 3)]


def test_run_select_closes_client_when_query_fails():
    class Failing(FakeClient):
        def query(self, sql, transport_settings=None):
            raise RuntimeError("boom")

    client = Failing()
    with pytest.raises(RuntimeError):
        run_select("SELECT 1", max_rows=1, client_factory=lambda: client)
    assert client.closed


def test_limited_strips_trailing_line_comment_after_semicolon():
    assert limited("SELECT 1; -- top hours", 10) == "SELECT * FROM (\nSELECT 1\n) LIMIT 11"


def test_limited_strips_block_comments_around_semicolon():
    assert limited("SELECT 1 /* a */ ; /* b */", 10) == "SELECT * FROM (\nSELECT 1\n) LIMIT 11"


def test_limited_keeps_string_literals_that_look_like_comments():
    assert (
        limited("SELECT '--x;' AS s; -- c", 10)
        == "SELECT * FROM (\nSELECT '--x;' AS s\n) LIMIT 11"
    )


def test_run_select_dedupes_repeated_columns():
    client = FakeClient(lambda sql: FakeResult(("a", "b", "a"), [(1, 2, 1)]))
    out = run_select("SELECT 1", max_rows=10, client_factory=lambda: client)
    assert out.columns == ["a", "b"]
    assert out.rows == [{"a": 1, "b": 2}]


def test_run_select_converts_values_to_jsonable():
    client = FakeClient(lambda sql: FakeResult(("big",), [(2**60,)]))
    out = run_select("SELECT 1", max_rows=10, client_factory=lambda: client)
    assert out.rows == [{"big": str(2**60)}]


def test_stats_partial_summary():
    assert QueryStats.from_summary({"read_rows": "5"}) == QueryStats(5, 0, 0)


def test_close_failure_after_success_is_not_fatal(caplog):
    class BadClose(FakeClient):
        def close(self):
            raise OSError("close failed")

    client = BadClose(lambda sql: FakeResult(("n",), [(1,)]))
    with caplog.at_level(logging.WARNING, logger="visual-tools"):
        out = run_select("SELECT 1", max_rows=10, client_factory=lambda: client)
    assert out.rows == [{"n": 1}]
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_close_failure_does_not_mask_query_error():
    class Both(FakeClient):
        def query(self, sql, transport_settings=None):
            raise RuntimeError("Code: 47")

        def close(self):
            raise OSError("close failed")

    with pytest.raises(RuntimeError, match="Code: 47"):
        run_select("SELECT 1", max_rows=1, client_factory=lambda: Both())
