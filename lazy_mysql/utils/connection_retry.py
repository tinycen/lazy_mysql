"""MySQL 连接异常的重试判定。

读/写超时（ReadTimeoutError / WriteTimeoutError）不参与重试：
超时意味着 SQL 可能已在服务端执行、但响应没回来，重连重放会让 DML 重复执行
（例如逐条 INSERT 的明细多写一行），因此直接抛错收口。
"""
# 读/写超时：连接状态不可信，直接失败，不重放 SQL
_SOCKET_TIMEOUT_ERRORS = (
    "the read operation timed out",
    "the write operation timed out",
)

# 仅匹配已知的连接中断或建连失败；实际重连次数由调用方控制。
_RETRYABLE_CONNECTION_ERRORS = (
    "Lost connection to MySQL server",
    "TimeoutError",
    "connection timeout",
)


def is_socket_timeout_error(error) -> bool:
    """判断是否为 socket 读/写超时（这类错误不重试）。"""
    message = str(error).lower()
    return any(keyword in message for keyword in _SOCKET_TIMEOUT_ERRORS)


def should_retry_connection_error(error, retry_count: int) -> bool:
    """在首次遇到可重试的连接异常时返回 ``True``。"""
    if retry_count != 0:
        return False

    if is_socket_timeout_error(error):
        return False

    error_message = str(error).lower()
    return any(
        keyword.lower() in error_message
        for keyword in _RETRYABLE_CONNECTION_ERRORS
    )
