import logging
import time
import mysql.connector
from mysql.connector.abstracts import MySQLConnectionAbstract, MySQLCursorAbstract
from mysql.connector.errors import ConnectionTimeoutError, InterfaceError
from mysql.connector.pooling import PooledMySQLConnection
from ..models.mysql_config import MySQLConfig

logger = logging.getLogger(__name__)

def _check_connector_version():
    try:
        version_tuple = tuple(map(int, mysql.connector.__version__.split('.')[:2]))
        if version_tuple < (9, 4):
            print(f"警告: MySQL连接器版本{mysql.connector.__version__}已过时，建议升级到9.4.0或更高版本")
            print("pip install --upgrade mysql-connector-python")
    except Exception:
        return

# 获取数据库连接和游标
def connection(sql_config=None, database=None,dict_cursor=False, max_retries=5,
    retry_delay_base=5) -> tuple[MySQLConnectionAbstract | PooledMySQLConnection, MySQLCursorAbstract]:
    """
    建立数据库连接并返回连接对象和游标对象

    Args:
        sql_config (object, optional): 数据库配置对象，包含host, port, user, passwd, database等属性。
            传入None时自动从系统环境变量读取配置。
        database (str, optional): 数据库名称，database参数优先使用，默认使用 sql_config.database
        max_retries (int, optional): 最大重试次数，默认为5次
        retry_delay_base (int, optional): 重试延迟基数（秒），默认为5秒，第n次重试延迟为 retry_delay_base * n 秒
    Returns:
        tuple: (数据库连接对象, 游标对象)
    """
    sql_config = MySQLConfig.resolve(sql_config)

    if database is None:
        database = getattr(sql_config, "database", None)
    
    retry_count = 0
    last_exception = None
    '''
    mysql.connector.connect 支持的详细连接参数介绍：
        https://dev.mysql.com/doc/connector-python/en/connector-python-connectargs.html
    '''
    _check_connector_version()

    # 超时参数：connect_timeout 只约束建连/握手（驱动握手成功后会把 socket 超时复位，
    # 见 mysql/connector/connection.py:_open_connection），read/write_timeout 约束每次收发。
    # connect_timeout 默认 10 秒且不可关闭（MySQLConfig 保证始终为正整数），避免对端
    # 「TCP 通但不回握手」时 socket 永久阻塞；read/write_timeout 默认 None（不限）。
    connect_kwargs = dict(
        host=sql_config.host,
        port=sql_config.port,
        user=sql_config.user,
        password=sql_config.passwd,
        database=database,
        buffered=True,
        use_pure=True,
        allow_local_infile=True,
    )
    if sql_config.connect_timeout is not None:
        connect_kwargs["connection_timeout"] = sql_config.connect_timeout   # 与 connect_timeout 等价
    if sql_config.read_timeout:
        connect_kwargs["read_timeout"] = sql_config.read_timeout
    if sql_config.write_timeout:
        connect_kwargs["write_timeout"] = sql_config.write_timeout

    while retry_count <= max_retries:
        logger.info(
            "Connecting to MySQL %s:%s (connect_timeout=%ss, attempt %d/%d)",
            sql_config.host, sql_config.port, sql_config.connect_timeout,
            retry_count + 1, max_retries + 1,
        )
        try:
            # 新版本使用password参数和推荐参数
            # buffered=True - 缓冲查询结果，避免多次查询时出现'Unread result found'错误
            # pool_size=5 - 连接池最大连接数，控制并发连接数量，
            # pool_reset_session=True - 连接返回池时重置会话变量，确保连接状态干净
            # pool_name="shop_pool" - 连接池名称，用于标识和管理连接池 
            # 如果设置了 pool_reset_session 就必须设置 pool_name ，省略会报错- AttributeError: 
            # Pool name 'rm-wz93y5afvf5uto.mysql.rds.aliyuncs.com_3306_root_yqq_new_schema' is too long
            # use_pure=True - 使用纯Python实现而非C扩展，提高兼容性，减少外部依赖（实测，设置在为False会导致连接失败！）
            # allow_local_infile=True - 启用LOAD DATA LOCAL INFILE功能，允许从本地文件加载数据
            mydb = mysql.connector.connect(**connect_kwargs)
            mycursor = mydb.cursor(buffered=True,dictionary=dict_cursor)    
            # dictionary = True 查询返回字典列表[{'id': 1, 'name': 'a'}, {'id': 2, 'name': 'b'}]  
            # dictionary = False 查询返回元组列表[(1, 'a'), (2, 'b')]  
            
            return mydb, mycursor

        except TypeError as e:
            # 重新抛出原始的TypeError，保留详细错误信息
            raise TypeError(f"数据库连接参数类型错误: {str(e)}") from e
                
        except (ConnectionTimeoutError, InterfaceError) as e:
            last_exception = e
            if retry_count < max_retries:
                retry_count += 1
                delay = retry_delay_base * retry_count
                logger.warning(
                    "MySQL 连接失败（%s），正在进行第 %d/%d 次重试，等待 %d 秒...",
                    e, retry_count, max_retries, delay,
                )
                time.sleep(delay)
            else:
                break

    # 如果 没有命中重试：
    # Python 中如果一个异常没有被任何 except 子句匹配，它会直接带着原始 traceback 向上传播（报 raise）

    # 如果重试次数用完（ 则必然抛出 last_exception ）仍然失败，抛出最后一次的异常
    if last_exception is not None:
        raise last_exception
    raise Exception("连接失败，已达到最大重试次数")
