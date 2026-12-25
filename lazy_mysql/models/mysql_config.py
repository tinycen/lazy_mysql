"""
MySQL数据库配置类
"""

import os
from typing import Any, ClassVar

from pydantic import BaseModel, field_validator

class MySQLConfig(BaseModel):
    """MySQL数据库配置类"""

    _ENV_HOST: ClassVar[str] = "LAZY_MYSQL_HOST"
    _ENV_PORT: ClassVar[str] = "LAZY_MYSQL_PORT"
    _ENV_USER: ClassVar[str] = "LAZY_MYSQL_USER"
    _ENV_PASSWD: ClassVar[str] = "LAZY_MYSQL_PASSWD"
    _ENV_DATABASE: ClassVar[str] = "LAZY_MYSQL_DATABASE"
    _ENV_CONNECT_TIMEOUT: ClassVar[str] = "LAZY_MYSQL_CONNECT_TIMEOUT"
    _ENV_READ_TIMEOUT: ClassVar[str] = "LAZY_MYSQL_READ_TIMEOUT"
    _ENV_WRITE_TIMEOUT: ClassVar[str] = "LAZY_MYSQL_WRITE_TIMEOUT"

    # 建连/握手超时默认值（秒）。必须默认有上限：驱动在 connect_timeout=None 时
    # 让 socket 完全阻塞，连到「TCP 通但不回握手」的对端会永不返回、不抛异常，
    # 重试与日志都无从介入。因此该值不支持通过 None/空值关闭，只能调大。
    DEFAULT_CONNECT_TIMEOUT: ClassVar[int] = 10

    host: str | None = None
    port: int | None = None
    user: str | None = None
    passwd: str | None = None
    database: str | None = None
    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT   # 建连/握手超时（秒），默认 10，不可关闭
    read_timeout: int | None = None      # 单次 socket recv 超时（秒），None = 不限
    write_timeout: int | None = None     # 单次 socket send 超时（秒），None = 不限

    @field_validator("host", "user", "passwd", "database", mode="before")
    @classmethod
    def _empty_str_to_none(cls, v: Any) -> Any:
        if v == "":
            return None
        return v

    @field_validator("port", mode="before")
    @classmethod
    def _coerce_port(cls, v: Any) -> Any:
        if v is None or v == "":
            return None
        try:
            return int(v)
        except (TypeError, ValueError) as e:
            raise ValueError(f"MySQL port 必须是整数，收到：{v!r}") from e

    @staticmethod
    def _parse_timeout(v: Any, hint: str) -> int:
        # bool 是 int 子类需显式拒绝；浮点不静默取整，与「必须是正整数」文案一致。
        # 数字字符串仍放行（环境变量取值场景必需）。
        if isinstance(v, bool) or not isinstance(v, (int, str)):
            raise ValueError(f"timeout 必须是正整数{hint}，收到：{v!r}")
        try:
            timeout = int(v)
        except (TypeError, ValueError) as e:
            raise ValueError(f"timeout 必须是正整数{hint}，收到：{v!r}") from e
        if timeout <= 0:
            raise ValueError(f"timeout 必须大于 0{hint}，收到：{timeout}")
        return timeout

    @field_validator("connect_timeout", mode="before")
    @classmethod
    def _coerce_connect_timeout(cls, v: Any) -> Any:
        # 未配置（None/空串）时落到默认 10 秒；不支持通过 None 关闭建连超时
        if cls._is_empty_value(v):
            return cls.DEFAULT_CONNECT_TIMEOUT
        return cls._parse_timeout(v, "（默认 10 秒，不支持关闭）")

    @field_validator("read_timeout", "write_timeout", mode="before")
    @classmethod
    def _coerce_socket_timeout(cls, v: Any) -> Any:
        if cls._is_empty_value(v):
            return None
        return cls._parse_timeout(v, "（留空表示不限）")

    @staticmethod
    def _is_empty_value(value: Any) -> bool:
        return value is None or value == ""

    @classmethod
    def _read_env(cls) -> dict[str, Any]:
        def _get(key: str) -> str | None:
            raw = os.getenv(key)
            if cls._is_empty_value(raw):
                return None
            return raw

        return {
            "host": _get(cls._ENV_HOST),
            "port": _get(cls._ENV_PORT),
            "user": _get(cls._ENV_USER),
            "passwd": _get(cls._ENV_PASSWD),
            "database": _get(cls._ENV_DATABASE),
            "connect_timeout": _get(cls._ENV_CONNECT_TIMEOUT),
            "read_timeout": _get(cls._ENV_READ_TIMEOUT),
            "write_timeout": _get(cls._ENV_WRITE_TIMEOUT),
        }

    @classmethod
    def _first_non_empty(cls, *values: Any) -> Any:
        for value in values:
            if not cls._is_empty_value(value):
                return value
        return None

    @classmethod
    def from_env(cls, *, host=None, port=None, user=None, passwd=None, database=None,
                connect_timeout=None, read_timeout=None, write_timeout=None):
        """从系统环境变量读取MySQL配置；显式传入的字段优先级更高，空值不会覆盖已有值。"""
        env = cls._read_env()

        return cls(
            host=cls._first_non_empty(host, env["host"]),
            port=cls._first_non_empty(port, env["port"]),
            user=cls._first_non_empty(user, env["user"]),
            passwd=cls._first_non_empty(passwd, env["passwd"]),
            database=cls._first_non_empty(database, env["database"]),
            connect_timeout=cls._first_non_empty(connect_timeout, env["connect_timeout"]),
            read_timeout=cls._first_non_empty(read_timeout, env["read_timeout"]),
            write_timeout=cls._first_non_empty(write_timeout, env["write_timeout"]),
        )

    @classmethod
    def from_dict(cls, sql_config):
        """从字典读取MySQL配置；空值不覆盖，缺失字段从环境变量补齐。"""
        return cls.resolve(sql_config)

    @classmethod
    def resolve(cls, sql_config=None, *, host=None, port=None, user=None, passwd=None, database=None,
                connect_timeout=None, read_timeout=None, write_timeout=None):
        """
        统一解析配置来源，优先级：显式参数 > 字典/配置对象 > 环境变量。

        空值（None 或 ''）不会覆盖已有值。
        """
        base_host = None
        base_port = None
        base_user = None
        base_passwd = None
        base_database = None
        base_connect_timeout = None
        base_read_timeout = None
        base_write_timeout = None

        config_dict = None
        if isinstance(sql_config, dict):
            config_dict = dict(sql_config)
        elif sql_config is not None:
            base_host = getattr(sql_config, "host", None)
            base_port = getattr(sql_config, "port", None)
            base_user = getattr(sql_config, "user", None)
            base_passwd = getattr(sql_config, "passwd", None)
            base_database = getattr(sql_config, "database", None)
            base_connect_timeout = getattr(sql_config, "connect_timeout", None)
            # Pydantic 实例上未显式赋值的 connect_timeout 会携带字段默认值 10（非空），
            # 若直接参与合并会屏蔽环境变量补齐。经 model_fields_set 区分「显式提供」
            # 与「默认回落」：未显式赋值时置回 None，让环境变量仍可生效。
            if isinstance(sql_config, BaseModel) and "connect_timeout" not in sql_config.model_fields_set:
                base_connect_timeout = None
            base_read_timeout = getattr(sql_config, "read_timeout", None)
            base_write_timeout = getattr(sql_config, "write_timeout", None)

        if config_dict is not None:
            base_host = cls._first_non_empty(base_host, config_dict.get("host"))
            base_port = cls._first_non_empty(base_port, config_dict.get("port"))
            base_user = cls._first_non_empty(base_user, config_dict.get("user"))
            base_passwd = cls._first_non_empty(base_passwd, config_dict.get("passwd"))
            base_database = cls._first_non_empty(
                base_database,
                config_dict.get("database"),
            )
            base_connect_timeout = cls._first_non_empty(
                base_connect_timeout,
                config_dict.get("connect_timeout"),
            )
            base_read_timeout = cls._first_non_empty(
                base_read_timeout,
                config_dict.get("read_timeout"),
            )
            base_write_timeout = cls._first_non_empty(
                base_write_timeout,
                config_dict.get("write_timeout"),
            )

        merged_host = cls._first_non_empty(host, base_host)
        merged_port = cls._first_non_empty(port, base_port)
        merged_user = cls._first_non_empty(user, base_user)
        merged_passwd = cls._first_non_empty(passwd, base_passwd)
        merged_database = cls._first_non_empty(database, base_database)
        merged_connect_timeout = cls._first_non_empty(connect_timeout, base_connect_timeout)
        merged_read_timeout = cls._first_non_empty(read_timeout, base_read_timeout)
        merged_write_timeout = cls._first_non_empty(write_timeout, base_write_timeout)

        return cls.from_env(
            host=merged_host,
            port=merged_port,
            user=merged_user,
            passwd=merged_passwd,
            database=merged_database,
            connect_timeout=merged_connect_timeout,
            read_timeout=merged_read_timeout,
            write_timeout=merged_write_timeout,
        )
# 默认配置
DEFAULT_MYSQL_CONFIG = MySQLConfig.resolve()
