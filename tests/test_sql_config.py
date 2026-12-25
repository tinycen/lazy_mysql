from pydantic import ValidationError
import pytest

from lazy_mysql import MySQLConfig, SQLExecutor
from lazy_mysql.utils.connect import connection


def test_mysql_config_from_env(monkeypatch):
    monkeypatch.setenv("LAZY_MYSQL_HOST", "db.example.com")
    monkeypatch.setenv("LAZY_MYSQL_PORT", "3307")
    monkeypatch.setenv("LAZY_MYSQL_USER", "app_user")
    monkeypatch.setenv("LAZY_MYSQL_PASSWD", "secret")
    monkeypatch.setenv("LAZY_MYSQL_DATABASE", "app_db")

    config = MySQLConfig.from_env()

    assert config.host == "db.example.com"
    assert config.port == 3307
    assert config.user == "app_user"
    assert config.passwd == "secret"
    assert config.database == "app_db"


def test_mysql_config_resolve_none_reads_from_env(monkeypatch):
    monkeypatch.setenv("LAZY_MYSQL_HOST", "env-host")
    monkeypatch.setenv("LAZY_MYSQL_PASSWD", "env-pass")

    config = MySQLConfig.resolve(None)

    assert isinstance(config, MySQLConfig)
    assert config.host == "env-host"


def test_mysql_config_resolve_accepts_dict():
    config = MySQLConfig.resolve({
        "host": "dict-host",
        "port": "3308",
        "user": "dict-user",
        "passwd": "dict-secret",
        "database": "dict-db",
    })

    assert isinstance(config, MySQLConfig)
    assert config.host == "dict-host"
    assert config.port == 3308
    assert config.user == "dict-user"
    assert config.passwd == "dict-secret"
    assert config.database == "dict-db"


def test_mysql_config_resolve_dict_fills_missing_values_from_env(monkeypatch):
    monkeypatch.setenv("LAZY_MYSQL_HOST", "env-host")
    monkeypatch.setenv("LAZY_MYSQL_PORT", "3310")
    monkeypatch.setenv("LAZY_MYSQL_USER", "env-user")
    monkeypatch.setenv("LAZY_MYSQL_PASSWD", "env-secret")

    config = MySQLConfig.resolve({"database": "param-db"})

    assert config.host == "env-host"
    assert config.port == 3310
    assert config.user == "env-user"
    assert config.passwd == "env-secret"
    assert config.database == "param-db"


def test_sql_executor_accepts_optional_sql_config(monkeypatch):
    captured = {}

    class DummyConnection:
        def close(self):
            pass

    class DummyCursor:
        def close(self):
            pass

    def fake_connection(sql_config=None, database=None, dict_cursor=False):
        captured["sql_config"] = sql_config
        captured["database"] = database
        captured["dict_cursor"] = dict_cursor
        return DummyConnection(), DummyCursor()

    monkeypatch.setenv("LAZY_MYSQL_HOST", "executor-host")
    monkeypatch.setenv("LAZY_MYSQL_PASSWD", "executor-pass")
    monkeypatch.setenv("LAZY_MYSQL_DATABASE", "test_db")
    monkeypatch.setattr("lazy_mysql.executor.connection", fake_connection)

    executor = SQLExecutor()
    executor.close()

    assert isinstance(captured["sql_config"], MySQLConfig)
    assert captured["sql_config"].host == "executor-host"
    assert captured["database"] == "test_db"
    assert captured["dict_cursor"] is False


def test_sql_executor_accepts_dict_sql_config(monkeypatch):
    captured = {}

    class DummyConnection:
        def close(self):
            pass

    class DummyCursor:
        def close(self):
            pass

    def fake_connection(sql_config=None, database=None, dict_cursor=False):
        captured["sql_config"] = sql_config
        captured["database"] = database
        captured["dict_cursor"] = dict_cursor
        return DummyConnection(), DummyCursor()

    monkeypatch.setattr("lazy_mysql.executor.connection", fake_connection)

    executor = SQLExecutor({
        "host": "executor-dict-host",
        "passwd": "executor-secret",
        "database": "executor-db",
    })
    executor.close()

    assert isinstance(captured["sql_config"], MySQLConfig)
    assert captured["sql_config"].host == "executor-dict-host"
    assert captured["sql_config"].passwd == "executor-secret"
    assert captured["sql_config"].database == "executor-db"


def test_connection_does_not_force_database(monkeypatch):
    captured = {}

    class DummyConnection:
        def cursor(self, buffered=True, dictionary=False):
            return object()

    def fake_connect(**kwargs):
        captured.update(kwargs)
        return DummyConnection()

    monkeypatch.delenv("LAZY_MYSQL_DATABASE", raising=False)
    monkeypatch.setenv("LAZY_MYSQL_HOST", "env-host")
    monkeypatch.setenv("LAZY_MYSQL_PASSWD", "env-secret")
    monkeypatch.setattr("lazy_mysql.utils.connect.mysql.connector.connect", fake_connect)

    connection(max_retries=0)

    assert captured["host"] == "env-host"
    assert captured["password"] == "env-secret"
    assert captured["database"] is None


def test_connection_database_argument_overrides_config(monkeypatch):
    captured = {}

    class DummyConnection:
        def cursor(self, buffered=True, dictionary=False):
            return object()

    def fake_connect(**kwargs):
        captured.update(kwargs)
        return DummyConnection()

    monkeypatch.setattr("lazy_mysql.utils.connect.mysql.connector.connect", fake_connect)

    connection({"database": "config-db"}, database="argument-db", max_retries=0)

    assert captured["database"] == "argument-db"


def test_mysql_config_timeouts_from_env(monkeypatch):
    monkeypatch.setenv("LAZY_MYSQL_CONNECT_TIMEOUT", "10")
    monkeypatch.setenv("LAZY_MYSQL_READ_TIMEOUT", "300")
    monkeypatch.setenv("LAZY_MYSQL_WRITE_TIMEOUT", "")

    config = MySQLConfig.resolve(None)

    assert config.connect_timeout == 10
    assert config.read_timeout == 300
    assert config.write_timeout is None


def test_mysql_config_timeouts_explicit_overrides_dict_and_env(monkeypatch):
    monkeypatch.setenv("LAZY_MYSQL_READ_TIMEOUT", "300")

    config = MySQLConfig.resolve({"read_timeout": 120}, read_timeout=60)

    assert config.read_timeout == 60


def test_mysql_config_empty_timeout_does_not_override(monkeypatch):
    monkeypatch.setenv("LAZY_MYSQL_CONNECT_TIMEOUT", "10")

    config = MySQLConfig.resolve({"connect_timeout": 20}, connect_timeout="")

    assert config.connect_timeout == 20


def test_mysql_config_rejects_non_positive_timeout():
    with pytest.raises(ValidationError):
        MySQLConfig(read_timeout=0)

    with pytest.raises(ValidationError):
        MySQLConfig(connect_timeout=-1)


def test_mysql_config_rejects_float_and_bool_timeout():
    # 浮点不静默取整、bool 不当作 1，与「必须是正整数」文案一致
    with pytest.raises(ValidationError):
        MySQLConfig(read_timeout=1.5)

    with pytest.raises(ValidationError):
        MySQLConfig(write_timeout=True)

    # 数字字符串仍支持（环境变量取值场景）
    assert MySQLConfig(read_timeout="300").read_timeout == 300


def test_connection_passes_timeouts(monkeypatch):
    captured = {}

    class DummyConnection:
        def cursor(self, buffered=True, dictionary=False):
            return object()

    def fake_connect(**kwargs):
        captured.update(kwargs)
        return DummyConnection()

    monkeypatch.setattr("lazy_mysql.utils.connect.mysql.connector.connect", fake_connect)
    monkeypatch.delenv("LAZY_MYSQL_WRITE_TIMEOUT", raising=False)

    connection({"host": "h", "passwd": "p", "connect_timeout": 10, "read_timeout": 300},
               max_retries=0)

    assert captured["connection_timeout"] == 10
    assert captured["read_timeout"] == 300
    assert "write_timeout" not in captured


def test_connect_timeout_defaults_to_10_and_cannot_be_disabled(monkeypatch):
    monkeypatch.delenv("LAZY_MYSQL_CONNECT_TIMEOUT", raising=False)

    assert MySQLConfig().connect_timeout == 10
    assert MySQLConfig(connect_timeout=None).connect_timeout == 10
    assert MySQLConfig(connect_timeout="").connect_timeout == 10
    assert MySQLConfig.resolve({}).connect_timeout == 10
    assert MySQLConfig.resolve({"connect_timeout": None}).connect_timeout == 10


def test_connect_timeout_can_still_be_raised(monkeypatch):
    monkeypatch.setenv("LAZY_MYSQL_CONNECT_TIMEOUT", "30")

    assert MySQLConfig.resolve().connect_timeout == 30
    assert MySQLConfig(connect_timeout=25).connect_timeout == 25


def test_resolve_instance_unset_connect_timeout_falls_back_to_env(monkeypatch):
    # 未显式赋值的实例携带字段默认值 10，不应屏蔽环境变量补齐
    monkeypatch.setenv("LAZY_MYSQL_CONNECT_TIMEOUT", "30")

    assert MySQLConfig.resolve(MySQLConfig()).connect_timeout == 30


def test_resolve_instance_explicit_connect_timeout_still_wins(monkeypatch):
    monkeypatch.setenv("LAZY_MYSQL_CONNECT_TIMEOUT", "30")

    assert MySQLConfig.resolve(MySQLConfig(connect_timeout=10)).connect_timeout == 10


def test_resolve_instance_unset_connect_timeout_defaults_to_10(monkeypatch):
    monkeypatch.delenv("LAZY_MYSQL_CONNECT_TIMEOUT", raising=False)

    assert MySQLConfig.resolve(MySQLConfig()).connect_timeout == 10


def test_connection_instance_env_connect_timeout(monkeypatch):
    captured = {}

    class DummyConnection:
        def cursor(self, buffered=True, dictionary=False):
            return object()

    def fake_connect(**kwargs):
        captured.update(kwargs)
        return DummyConnection()

    monkeypatch.setenv("LAZY_MYSQL_CONNECT_TIMEOUT", "30")
    monkeypatch.setattr("lazy_mysql.utils.connect.mysql.connector.connect", fake_connect)

    connection(MySQLConfig(), max_retries=0)

    assert captured["connection_timeout"] == 30


def test_connection_passes_default_connect_timeout_and_omits_other_timeouts(monkeypatch):
    captured = {}

    class DummyConnection:
        def cursor(self, buffered=True, dictionary=False):
            return object()

    def fake_connect(**kwargs):
        captured.update(kwargs)
        return DummyConnection()

    monkeypatch.delenv("LAZY_MYSQL_CONNECT_TIMEOUT", raising=False)
    monkeypatch.delenv("LAZY_MYSQL_READ_TIMEOUT", raising=False)
    monkeypatch.delenv("LAZY_MYSQL_WRITE_TIMEOUT", raising=False)
    monkeypatch.setattr("lazy_mysql.utils.connect.mysql.connector.connect", fake_connect)

    connection(max_retries=0)

    assert captured["connection_timeout"] == 10
    assert "read_timeout" not in captured
    assert "write_timeout" not in captured
