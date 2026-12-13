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

    host: str | None = None
    port: int | None = None
    user: str | None = None
    passwd: str | None = None
    database: str | None = None
    connect_timeout: int | None = None   # 建连/握手超时（秒），None = 不限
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

    @field_validator("connect_timeout", "read_timeout", "write_timeout", mode="before")
    @classmethod
    def _coerce_timeout(cls, v: Any) -> Any:
        if v is None or v == "":
            return None
        # bool 是 int 子类需显式拒绝；浮点不静默取整，与「必须是正整数」文案一致。
        # 数字字符串仍放行（环境变量取值场景必需）。
        if isinstance(v, bool) or not isinstance(v, (int, str)):
            raise ValueError(f"timeout 必须是正整数（留空表示不限），收到：{v!r}")
        try:
            timeout = int(v)
        except (TypeError, ValueError) as e:
            raise ValueError(f"timeout 必须是正整数（留空表示不限），收到：{v!r}") from e
        if timeout <= 0:
            raise ValueError(f"timeout 必须大于 0（留空表示不限），收到：{timeout}")
        return timeout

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
