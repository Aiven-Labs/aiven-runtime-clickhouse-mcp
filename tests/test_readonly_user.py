import pytest

from loader import readonly_user
from loader.nyc_taxi import sql_string
from loader.readonly_user import statements

PASSWORD = "a" * 32


def test_statements_set_the_password_settings_and_exactly_one_grant():
    assert statements(PASSWORD) == [
        f"CREATE USER IF NOT EXISTS mcp_readonly IDENTIFIED WITH sha256_password BY '{PASSWORD}' SETTINGS readonly = 2",
        f"ALTER USER mcp_readonly IDENTIFIED WITH sha256_password BY '{PASSWORD}' SETTINGS readonly = 2",
        "REVOKE ALL ON *.* FROM mcp_readonly",
        "GRANT SELECT ON nyc_taxi.* TO mcp_readonly",
    ]


def test_a_password_with_quotes_and_backslashes_is_escaped():
    password = "it's\\x'; DROP USER x; --" + "y" * 8
    create, alter, *_ = statements(password)
    for statement in (create, alter):
        assert f"BY {sql_string(password)} SETTINGS" in statement
        assert f"BY '{password}'" not in statement


@pytest.mark.parametrize("length,ok", [(15, False), (16, True)])
def test_the_minimum_password_length_is_16(length, ok):
    if ok:
        assert statements("p" * length)
    else:
        with pytest.raises(ValueError, match="at least 16 characters; generate one with: openssl rand -hex 32"):
            statements("p" * length)


class AdminClient:
    def __init__(self, fail_on: str | None = None):
        self.commands: list[str] = []
        self.fail_on = fail_on
        self.closed = False

    def command(self, sql):
        self.commands.append(sql)
        if self.fail_on and sql.startswith(self.fail_on):
            raise RuntimeError("Code: 497. Not enough privileges")

    def close(self):
        self.closed = True


def test_main_runs_the_statements_and_closes_the_client(monkeypatch, capsys):
    client = AdminClient()
    monkeypatch.setattr("loader.connection.admin_client", lambda: client)
    monkeypatch.setenv("MCP_READONLY_PASSWORD", PASSWORD)
    assert readonly_user.main() == 0
    assert client.commands == statements(PASSWORD)
    assert client.closed
    out = capsys.readouterr().out
    assert "mcp_readonly is set up: it can only SELECT from nyc_taxi.*" in out
    assert "CLICKHOUSE_USER=mcp_readonly" in out


def test_main_closes_the_client_when_a_statement_fails(monkeypatch):
    client = AdminClient(fail_on="GRANT")
    monkeypatch.setattr("loader.connection.admin_client", lambda: client)
    monkeypatch.setenv("MCP_READONLY_PASSWORD", PASSWORD)
    with pytest.raises(RuntimeError, match="Code: 497"):
        readonly_user.main()
    assert client.closed


def test_main_rejects_a_short_password_before_connecting(monkeypatch, capsys):
    monkeypatch.setattr("loader.connection.admin_client", lambda: pytest.fail("must not connect"))
    monkeypatch.setenv("MCP_READONLY_PASSWORD", "short")
    assert readonly_user.main() == 2
    assert "at least 16" in capsys.readouterr().err


def test_main_reports_missing_connection_settings_with_exit_code_2(monkeypatch, capsys):
    for name in ("CLICKHOUSE_HOST", "CLICKHOUSE_USER", "CLICKHOUSE_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MCP_READONLY_PASSWORD", PASSWORD)
    assert readonly_user.main() == 2
    assert "Missing required environment variables" in capsys.readouterr().err
