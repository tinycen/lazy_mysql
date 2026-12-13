import logging
from unittest.mock import Mock

import pytest
from mysql.connector.errors import OperationalError, ReadTimeoutError, WriteTimeoutError
from sqlparse.exceptions import SQLParseError

from lazy_mysql.executor import SQLExecutor
from lazy_mysql.utils.connection_retry import is_socket_timeout_error, should_retry_connection_error
from lazy_mysql.tools.log_utils import format_sql_for_log


def make_executor():
    executor = object.__new__(SQLExecutor)
    executor.logger = Mock(spec=logging.Logger)
    executor.sql_config = object()
    executor.database = "test_db"
    executor.dict_cursor = False
    executor.mydb = Mock()
    executor.mycursor = Mock(statement="SELECT * FROM users WHERE id = 1")
    executor.close = Mock()
    return executor


def test_should_retry_connection_error_only_retries_known_first_failure():
    error = Exception("Lost connection to MySQL server")

    assert should_retry_connection_error(error, retry_count=0) is True
    assert should_retry_connection_error(error, retry_count=1) is False
    assert should_retry_connection_error(Exception("syntax error"), retry_count=0) is False


def test_socket_timeout_errors_are_not_retryable():
    # 驱动的 ReadTimeoutError 无参构造时已带默认文案（含 "The Read Operation timed out"），
    # 因此这里直接断言：读/写超时一律不重试。
    assert is_socket_timeout_error(ReadTimeoutError()) is True
    assert is_socket_timeout_error(WriteTimeoutError()) is True
    assert should_retry_connection_error(ReadTimeoutError(), retry_count=0) is False
    assert should_retry_connection_error(WriteTimeoutError(), retry_count=0) is False
    # 真正的断连（服务端主动断开）仍保留一次重连重跑
    assert should_retry_connection_error(
        OperationalError("Lost connection to MySQL server during query"), retry_count=0
    ) is True


def test_handle_connection_error_does_not_reconnect_on_timeout(monkeypatch):
    executor = make_executor()
    reconnect = Mock(return_value=(object(), object()))
    monkeypatch.setattr("lazy_mysql.executor.connection", reconnect)

    with pytest.raises(Exception, match="超时（连接已关闭，未重试）"):
        executor._handle_connection_error(
            ReadTimeoutError(), "execute", sql="select 1", params=None, needs_rollback=True
        )

    reconnect.assert_not_called()
    executor.mydb.rollback.assert_called_once_with()
    executor.close.assert_called_once_with()


def test_execute_does_not_replay_sql_on_read_timeout(monkeypatch):
    """读超时不得重连重跑：SQL 可能已在服务端执行，重放会重复写入。"""
    executor = make_executor()
    executor.mycursor = Mock(statement="insert into t values (1)")
    executor.mycursor.execute = Mock(side_effect=ReadTimeoutError())
    reconnect = Mock(return_value=(object(), object()))
    monkeypatch.setattr("lazy_mysql.executor.connection", reconnect)

    with pytest.raises(Exception, match="未重试"):
        executor.execute("insert into t values (%s)", (1,), commit=True)

    assert executor.mycursor.execute.call_count == 1
    reconnect.assert_not_called()


def test_handle_connection_error_reconnects_once(monkeypatch):
    executor = make_executor()
    new_db, new_cursor = object(), object()
    reconnect = Mock(return_value=(new_db, new_cursor))
    monkeypatch.setattr("lazy_mysql.executor.connection", reconnect)

    retried = executor._handle_connection_error(
        Exception("Lost connection to MySQL server"), "execute"
    )

    assert retried is True
    assert (executor.mydb, executor.mycursor) == (new_db, new_cursor)
    executor.close.assert_called_once_with()
    reconnect.assert_called_once_with(executor.sql_config, "test_db", dict_cursor=False)


def test_handle_connection_error_logs_rolls_back_closes_and_raises():
    executor = make_executor()

    with pytest.raises(Exception, match="SQL execute failed: syntax error"):
        executor._handle_connection_error(
            Exception("syntax error"),
            "execute",
            sql="select * from users where id = %s",
            params=(1,),
            needs_rollback=True,
        )

    executor.mydb.rollback.assert_called_once_with()
    executor.close.assert_called_once_with()
    assert any(
        call.args[0] == "%s:\n%s" and call.args[1] == "SQL"
        for call in executor.logger.error.call_args_list
    )
    assert any(
        call.args[0] == "Params: %s" for call in executor.logger.error.call_args_list
    )
    assert any(
        call.args[0] == "Full SQL (with params):\n%s"
        for call in executor.logger.error.call_args_list
    )


def test_batch_update_delegates_to_crud_implementation(monkeypatch):
    executor = object.__new__(SQLExecutor)
    batch_update_func = Mock()
    monkeypatch.setattr("lazy_mysql.executor.batch_update_func", batch_update_func)

    update_list = [{'fields': {'status': 'done'}, 'conditions': {'id': 1}}]
    executor.batch_update('orders', update_list, commit=True, self_close=True)

    batch_update_func.assert_called_once_with(
        executor, 'orders', update_list, True, True,
    )


def test_format_sql_for_log_returns_raw_sql_when_parser_fails(monkeypatch):
    sql = "select * from users"

    def raise_parse_error(*args, **kwargs):
        raise SQLParseError("invalid SQL")

    monkeypatch.setattr("lazy_mysql.tools.log_utils.sqlparse.format", raise_parse_error)

    assert format_sql_for_log(sql) == sql
