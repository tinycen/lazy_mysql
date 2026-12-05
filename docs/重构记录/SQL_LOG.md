# SQL 执行日志功能设计方案

> 状态：设计方案（待实现）
> 版本：v1
> 日期：2026-11-28
> 本文档中的性能数据均为本机实测所得，测量环境见[第 9 章](#9-性能预算与实测数据)。

---

## 1. 背景与目标

`lazy_mysql` 目前只有"执行失败"时才输出错误日志（`executor.py` 中的 `_log_failed_statement`）。正常执行的 SQL——无论成功还是失败——都没有留存痕迹，出问题时无法回溯"是谁、在什么时候、执行了哪条语句、影响了多少行"。

本方案为该库增加一个**可选的 SQL 执行日志**能力。

### 1.1 目标

| 编号 | 目标 |
|---|---|
| G1 | 通过环境变量开启，默认关闭，对现有用户零影响 |
| G2 | 记录每条经 `SQLExecutor` 执行的 SQL，并按语句类别（查询/插入/更新/删除等）分类 |
| G3 | 日志写入不得明显拖慢业务 SQL 的主流程 |
| G4 | 多进程、多线程同时写入同一份日志时不丢数据、不损坏 |
| G5 | 日志可被结构化查询（按类别、时间、耗时聚合） |
| G6 | 不引入任何第三方依赖 |
| G7 | 日志自身的任何故障都不能影响 SQL 的正常返回 |

### 1.2 非目标

- 不做审计级（合规、不可篡改、可追责）日志
- 不替代 APM / 慢查询分析工具
- 不记录绕过 `SQLExecutor` 的、直接操作游标的语句
- 不提供自定义回调（`on_sql_log` 等钩子）——见[附录 C](#附录-c为什么不提供自定义回调)
- 不做日志上传、远程聚合

---

## 2. 设计原则

1. **关闭即零成本**：默认关闭时，`execute()` 只多一次 `None` 判断。
2. **开启也不阻塞**：业务线程只做"计时 + 分类 + 入队"，真正的落库在后台线程完成。
3. **失败即静默**：日志模块内部所有操作包在 `try/except` 中，异常一律吞掉并计数；连续失败达阈值后自动禁用，不反复拖慢主流程。
4. **与现有日志体系隔离**：不复用 `self.logger`（它会 `propagate` 到 root，混入业务控制台输出），使用独立的 logger 且 `propagate=False`。
5. **配置优先级与库内既有约定一致**：显式参数 > 环境变量，空值不覆盖（对齐 `MySQLConfig.resolve` 的语义）。
6. **单写入点**：只在 `SQLExecutor.execute()` 一处采集，因为 `insert / update / delete / batch_update` 全部经由它，而 `select / query / exists` 又会通过 `result_formatter` 回到它。

---

## 3. 数据流总览

```
业务代码
  │
  ├─ executor.select(...) ──┐
  ├─ executor.insert(...) ──┤
  ├─ executor.update(...) ──┼──► SQLExecutor.execute()
  ├─ executor.delete(...) ──┤        │
  ├─ executor.query(...)  ──┤        ├─ [计时开始] perf_counter()
  └─ executor.exists(...) ──┘        ├─ 真正执行 SQL（MySQL 往返）
                                     ├─ [计时结束]
                                     ├─ classify_sql(sql) → category
                                     ├─ 组装 record（脱敏 + 截断）
                                     └─ writer.put(record)   ← 约 1 µs，非阻塞
                                              │
                                    ┌─────────▼──────────┐
                                    │  后台单线程 Writer  │
                                    │  攒 100 条 / 200 ms │
                                    │  一次事务批量写入    │
                                    └─────────┬──────────┘
                                              ▼
                                    logs/sql_log.db（SQLite, WAL）
```

---

## 4. 配置项

### 4.1 环境变量

沿用库内 `LAZY_MYSQL_` 前缀。

| 环境变量 | 取值 | 默认值 | 说明 |
|---|---|---|---|
| `LAZY_MYSQL_SQL_LOG` | `off` / `on` | `off` | 总开关 |
| `LAZY_MYSQL_SQL_LOG_DIR` | 目录路径 | `./logs` | 日志库所在目录，不存在则自动创建 |
| `LAZY_MYSQL_SQL_LOG_KEEP_DAYS` | 整数 | `7` | 保留天数，`0` 表示不清理 |
| `LAZY_MYSQL_SQL_LOG_PARAMS` | `none` / `masked` / `full` | `masked` | 参数记录级别 |

前三个是必知项，第四个一般不用改。

### 4.2 构造参数

```python
SQLExecutor(
    sql_config=None,
    database=None,
    dict_cursor=False,
    *,
    sql_log=None,          # None=跟随环境变量；True/False=强制开/关
    sql_log_dir=None,      # 覆盖 LAZY_MYSQL_SQL_LOG_DIR
    sql_log_keep_days=None # 覆盖 LAZY_MYSQL_SQL_LOG_KEEP_DAYS
)
```

优先级与库内其他配置一致：

```
显式参数 > 环境变量 > 内置默认值
```

`None` 和 `''` 视为"未提供"，不会覆盖下层值。

### 4.3 用法示例

```bash
# 方式一：环境变量（推荐，无需改代码）
export LAZY_MYSQL_SQL_LOG=on
export LAZY_MYSQL_SQL_LOG_DIR=/var/log/myapp/sql
```

```python
# 方式二：构造参数
executor = SQLExecutor(config, sql_log=True, sql_log_dir="./logs/sql")

# 方式三：环境变量全局开，个别实例关掉
executor = SQLExecutor(config, sql_log=False)
```

### 4.4 产物

```
<LOG_DIR>/
└── sql_log.db        # SQLite 数据库
    sql_log.db-wal    # WAL 模式下存在，勿单独删除/备份
    sql_log.db-shm    # WAL 模式下存在
```

> ⚠️ 备份或迁移日志时，`.db`、`.db-wal`、`.db-shm` 三个文件必须一起处理。

---

## 5. SQL 分类规则

### 5.1 类别定义

| category | 覆盖语句 | is_write |
|---|---|---|
| `SELECT` | `SELECT`、`WITH ... SELECT`、`SHOW`、`DESC`/`DESCRIBE`、`EXPLAIN` | 否 |
| `INSERT` | `INSERT`、`REPLACE`、`LOAD DATA` | 是 |
| `UPDATE` | `UPDATE`、`WITH ... UPDATE` | 是 |
| `DELETE` | `DELETE`、`WITH ... DELETE` | 是 |
| `DDL` | `CREATE`、`ALTER`、`DROP`、`TRUNCATE`、`RENAME` | 是 |
| `DCL` | `GRANT`、`REVOKE` | 是 |
| `TCL` | `BEGIN`、`START TRANSACTION`、`COMMIT`、`ROLLBACK`、`SAVEPOINT`、`RELEASE` | 视语句而定，统一记 `None` |
| `OTHER` | `SET`、`USE`、`CALL`、`DO`、无法识别 | 否 |

`is_write` 单独作为一列存储，便于审计时一条 SQL 就能筛出"最近有没有写操作"。

### 5.2 分类算法

```python
def classify_sql(sql: str) -> tuple[str, bool | None]:
    """返回 (category, is_write)，纯字符串运算，不解析语法树。"""
```

步骤：

1. **剥离前导注释与空白**。必须自己处理，原因见 5.3。
   - 行注释：`-- ...`、`# ...`
   - 块注释：`/* ... */`，包括 MySQL 版本注释 `/*!40101 ... */`
   - 允许任意多个前后叠加
2. **取首个关键字**（转大写）。
3. **若为 `WITH`**：向后扫描，跳过括号内的内容（CTE 主体），找到第一个位于括号外的
   `SELECT` / `INSERT` / `UPDATE` / `DELETE`，作为真实动词。
4. **若为 `START`**：向后看是否为 `TRANSACTION`，是则归 `TCL`。
5. 查 5.1 映射表，未命中则 `OTHER`。

### 5.3 为什么不能只看第一个单词

`resolve_sql()`（`sql_utils.py:435`）有一个关键行为：**只对从 `.sql` 文件加载的 SQL 剥离注释，对直接传入的 SQL 文本保持原样**。因此下面这些语句的首词都不是真正的动词：

```sql
-- 生成报表用
SELECT * FROM t;              -- 首词 "--"

/* batch delete */ DELETE FROM t WHERE id < 100;   -- 首词 "/*"

# 临时脚本
UPDATE t SET a = 1;           -- 首词 "#"

WITH recent AS (SELECT id FROM t WHERE dt > '2026-01-01')
DELETE FROM logs WHERE id IN (SELECT id FROM recent);   -- 首词 "WITH"，实为 DELETE
```

如果只用 `sql.lstrip()[:6].upper()` 判断，这四类全部分类错误。现有代码在 `executor.py:253-254` 就是用这种粗糙方式判断 SELECT 的——那处逻辑服务于"拒绝 SELECT 批量执行"，误判只是多抛一个 `ValueError`，可接受；而日志分类一旦错了会长期污染数据，不能沿用。

### 5.4 性能考量

不使用 `sqlparse.parse()`。批量插入时每条 SQL 都完整解析一遍语法树，开销量级完全不可接受。上述算法是单次正则 + 线性扫描，微秒级。

### 5.5 已知限制

- **多语句**（`;` 分隔）只按第一条的动词分类。mysql-connector 默认不允许一次执行多条语句，实际影响很小。
- **存储过程调用** `CALL xxx()` 归 `OTHER`，无法推断过程内部做了什么。

---

## 6. 日志记录字段

每条 SQL 执行产生一行记录：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | INTEGER | 自增主键 |
| `ts` | TEXT | ISO8601 带时区偏移，毫秒精度，如 `2026-11-28T14:03:21.482+08:00` |
| `category` | TEXT | 见第 5 章 |
| `is_write` | INTEGER | 1=写操作，0=读操作，NULL=不适用（TCL） |
| `method` | TEXT | 调用来源：`execute` / `select` / `insert` / `update` / `delete` / `batch_update` / `query` / `exists` |
| `database` | TEXT | 当前数据库名 |
| `duration_ms` | REAL | SQL 执行耗时（毫秒，保留 3 位小数） |
| `rowcount` | INTEGER | 受影响/返回行数，未知为 -1 |
| `batch_size` | INTEGER | 批量执行时的参数组数，非批量为 NULL |
| `success` | INTEGER | 1 成功，0 失败 |
| `error_type` | TEXT | 异常类名，成功为 NULL |
| `error_msg` | TEXT | 异常信息，截断至 1000 字符 |
| `retry` | INTEGER | 0=首次执行，1=重连后重试 |
| `pid` | INTEGER | 进程 ID |
| `sql` | TEXT | SQL 文本，截断至 4000 字符 |
| `sql_source` | TEXT | 若 SQL 来自 `.sql` 文件，记录文件路径；否则 NULL |
| `params` | TEXT | 参数 JSON，按脱敏级别处理，截断至 4000 字符 |

### 6.1 关于 `duration_ms` 的边界

- 只覆盖 `MySQLCursor.execute()` / `executemany()` 的往返耗时，**不含** `fetchall()` 取回结果集的时间。
- `select()` 走 `fetch_format()`，其内部先 `execute()` 再 fetch，因此日志记录的耗时短于调用方感知的总耗时。这是有意的：目的是衡量"语句在数据库侧花了多久"，取回时间受网络带宽和结果集体积影响，混在一起会失去可比性。
- 如需覆盖取回耗时，可在 `fetch_format()` 层另记一条（列入未来增强，本期不做）。

### 6.2 关于 `retry` 与重复记录

`execute()` 在连接异常时会递归调用自身重试（`executor.py:273-274`）：

```python
if self._handle_connection_error(e, "execute", retry_count, sql=sql, params=params, needs_rollback=commit):
    return self.execute(sql, params, commit, self_close, retry_count=1)
```

因此**一次业务调用在重试情况下会产生两条日志**（第一条 success=0/retry=0，第二条 retry=1）。

这是刻意的：它忠实反映"确实执行了两次"。查真实执行次数时请用：

```sql
SELECT COUNT(*) FROM sql_log WHERE success = 1;
```

---

## 7. SQLite 存储设计

### 7.1 表结构

```sql
CREATE TABLE IF NOT EXISTS sql_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT    NOT NULL,
    category    TEXT    NOT NULL,
    is_write    INTEGER,
    method      TEXT,
    database    TEXT,
    duration_ms REAL,
    rowcount    INTEGER,
    batch_size  INTEGER,
    success     INTEGER NOT NULL,
    error_type  TEXT,
    error_msg   TEXT,
    retry       INTEGER DEFAULT 0,
    pid         INTEGER,
    sql         TEXT,
    sql_source  TEXT,
    params      TEXT
);

CREATE INDEX IF NOT EXISTS idx_sql_log_ts ON sql_log(ts);
```

索引只建 `ts` 一个。每个额外索引都会按插入次数累加写成本，`category` 的过滤靠 `ts` 先缩小范围即可。

### 7.2 连接初始化（关键）

```python
conn = sqlite3.connect(db_path, timeout=5, isolation_level=None)

mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]   # 必须检查返回值
conn.execute("PRAGMA synchronous=NORMAL")
conn.execute("PRAGMA busy_timeout=5000")
```

这四行决定了整个方案的成败，逐条解释见[附录 B](#附录-b为什么必须wal普通模式慢在哪)。

**`journal_mode` 的返回值必须检查**：它返回修改后**实际生效**的模式。如果返回 `"delete"` 而不是 `"wal"`，说明 WAL 没启用成功（最常见原因是日志目录位于网络共享盘），此时应降级并输出一次警告，不能让用户以为日志正常在写。

**`synchronous` 是连接级设置**，不写进数据库文件，每条新连接都必须重新设置，漏设就退回最慢的配置。

### 7.3 保留策略

初始化时执行一次清理（不在每次写入时做）：

```sql
DELETE FROM sql_log
WHERE ts < :cutoff;   -- cutoff = now - KEEP_DAYS 天，ISO8601 字符串
```

- `KEEP_DAYS = 0` 时跳过清理
- 清理失败只记警告，不影响其他功能
- 清理后可选执行 `PRAGMA wal_checkpoint(TRUNCATE)` 回收文件空间

### 7.4 常用查询

```sql
-- 最近一天各类语句的数量与平均耗时
SELECT category, COUNT(*) AS cnt, ROUND(AVG(duration_ms), 2) AS avg_ms
FROM sql_log
WHERE ts >= datetime('now', '-1 day')
GROUP BY category
ORDER BY cnt DESC;

-- 最近有没有写操作
SELECT COUNT(*) FROM sql_log
WHERE is_write = 1 AND success = 1 AND ts >= datetime('now', '-1 day');

-- 最慢的 20 条
SELECT ts, category, duration_ms, rowcount, substr(sql, 1, 120) AS sql_head
FROM sql_log
WHERE success = 1
ORDER BY duration_ms DESC
LIMIT 20;

-- 失败语句
SELECT ts, error_type, error_msg, substr(sql, 1, 200)
FROM sql_log
WHERE success = 0
ORDER BY ts DESC
LIMIT 50;
```

---

## 8. 并发与写入模型

### 8.1 为什么需要队列

即使 SQLite 开 WAL 后每条提交只有约 91 µs，对"日志只是辅助"的场景仍然太贵。加上后台批量提交后降到约 20 µs，再叠加"业务线程只入队"后，主流程开销降到约 1 µs。

```python
# 业务线程侧（execute 内）
writer.put(record)     # queue.put，约 1 µs
```

### 8.2 Writer 结构

| 项 | 设计 |
|---|---|
| 队列 | `queue.SimpleQueue`，无界；若需上限则 10000，满时丢弃并计数 |
| 后台线程 | `daemon=True`，循环取数据，攒够 **100 条** 或超过 **200 ms** 就提交一次事务 |
| 连接归属 | 后台线程独占一个 `sqlite3.Connection`，`check_same_thread` 保持默认 |
| 复用粒度 | 按 `db_path` 全局单例 + 引用计数，避免多个 Executor 各起一个线程 |
| 关闭 | `flush(timeout=2.0)` 排空队列后提交；`close()` 中调用，并注册 `atexit` |

### 8.3 多进程写入

这是选择 SQLite 的核心原因。实测数据见[第 9 章](#9-性能预算与实测数据)：4 个进程同时写入同一份文本文件时，1600 条只写进 919 条，**静默丢失 42%**；SQLite + WAL 则 1600/1600 全部写入。

机制上，WAL 允许多读单写，进程间的写冲突只发生在提交瞬间，配合 `busy_timeout=5000` 排队即可，不需要业务代码做任何协调。

### 8.4 fork 场景的坑

Linux/macOS 上 `fork()` 之后，子进程**不继承后台线程**，但会继承 writer 对象和已入队的记录。若不处理，子进程里的队列数据永远无人消费。

处理方式：`put()` 前检查 `os.getpid()` 是否与 writer 创建时一致，不一致则丢弃旧 writer、按当前 pid 重建（懒初始化）。`multiprocessing` 的 `spawn` 方式（Windows 默认）走的是重新 import，天然不受影响，但同一套检查能同时覆盖两种模式。

### 8.5 与 `__del__` 的关系

`__del__` 在解释器关闭时不可靠（属性可能已被回收），**不依赖它做日志刷盘**。可靠路径是：

1. 业务显式调用 `executor.close()` → 触发 `flush()`
2. 程序正常退出 → `atexit` 兜底
3. 进程被 kill -9 / 断电 → 最多丢失队列中未提交的几百毫秒数据，可接受

---

## 9. 性能预算与实测数据

### 9.1 测量环境

| 项 | 值 |
|---|---|
| 操作系统 | Windows 11 Pro 10.0.26300 |
| Python | 3.14.9 |
| SQLite | 3.50.4（标准库 `sqlite3`） |
| 样本 | 2000 条记录，单条 JSON 317 字节 |
| 计时 | `time.perf_counter()` |

> 注意：以上为 Windows 实测。Linux 下 fsync 语义不同，绝对数值会有差异（通常更小），但各方案之间的量级关系一致。

### 9.2 单进程逐条写入开销

| 写入方式 | 每条开销 |
|---|---|
| 文本追加，每条 `fsync` | **1123.94 µs** |
| 文本追加，每条 `flush` | 22.61 µs |
| 文本追加，纯缓冲不刷盘 | 2.28 µs |
| SQLite 默认配置（`DELETE` + `FULL`），每条提交 | **7125.28 µs** |
| SQLite `WAL` + `NORMAL`，每条提交 | 91.20 µs |
| SQLite `WAL` + `NORMAL`，每 100 条提交 | 21.85 µs |
| SQLite `WAL` + `NORMAL`，每 1000 条提交 | 19.96 µs |

两个反直觉但关键的结论：

1. **SQLite 按默认配置用，比文本文件慢 300 倍**。7.1 ms/条 已经超过一次普通 MySQL 查询的耗时，是"日志拖慢主流程"风险最大的地方，而它恰好是 `sqlite3.connect()` 的默认行为。
2. **批量提交后，SQLite 与"每条 flush 的文本写入"基本持平**（约 20 µs），并发安全性却完全不同。

### 9.2.1 文件轮转策略的开销（补充测量）

为验证"减少单文件记录数是否会更快"，另做一组测量：2000 条，每条 314 字节。
（与 9.2 节的样本不同，故单文件基线数值略有差异，量级一致。）

| 写入方式 | 每条开销 | 文件数 |
|---|---|---|
| 单文件，纯缓冲写入 | **1.52 µs** | 1 |
| 单文件，每 100 条 `flush` | 1.55 µs | 1 |
| 轮转文件，每 100 条一个文件（缓冲） | 19.88 µs | 20 |
| 轮转文件，每 100 条一个文件（每条 `flush`） | 39.41 µs | 20 |
| 每条 SQL 一个文件 | **1841.29 µs** | 2000 |
| 每条 SQL 一个文件（目录内已有 2 万文件） | 1773.78 µs | 2000 |

结论：**换文件的频率是决定因素，缓冲区大小不是**。每次 `open()+close()` 的成本比一次 `write()` 高两个数量级，因此轮转频率越高越慢；"每条 SQL 一个文件"是所有候选方案中最慢的一个，比单文件慢 1200 倍。

详细分析见[附录 A.5](#a5-方案四文本轮转--每条-sql-一个文件为什么被否决)。

### 9.3 多进程并发写入

4 个进程 × 每个 400 条 = 期望 1600 条。

| 方式 | 实际写入 | 结果 |
|---|---|---|
| 多进程共享一个文本文件（`O_APPEND` 二进制追加） | 919 / 1600 | ❌ 静默丢失 42%，且无破损行、无报错 |
| 多进程共享一个文本文件（Python 文本模式 `open`） | 1000 / 1600 | ❌ 同样丢失 |
| 每个进程写独立文件 | 1600 / 1600 | ✅ 完整，但产生 N 个文件 |
| SQLite + WAL + 批量提交 | 1600 / 1600 | ✅ 完整 |

**文本单文件最危险的特性不是报错，而是它不报错**：文件内容看起来完全正常，逐行都能解析，只是少了一部分记录。这种损坏在生产中几乎不可能被发现。

需要说明的是：该现象是 Windows 上的实测结果。Linux 下小于 PIPE_BUF 的单次 `write` 在 `O_APPEND` 下通常具有原子性，**相同测试在 Ubuntu 上很可能复现不出来**——如果只在服务器上验证，会误以为方案没问题。

### 9.4 开启日志后的单条开销预算

| 环节 | 预估开销 |
|---|---|
| `perf_counter()` × 2 | < 0.5 µs |
| 注释剥离 + 分类（一次正则 + 线性扫描） | 1 ~ 5 µs（取决于 SQL 长度） |
| 脱敏 + 截断 + JSON 序列化 | 5 ~ 20 µs（长 params 更贵） |
| `queue.put()` | 约 1 µs |
| **主线程合计** | **约 10 ~ 30 µs** |
| 后台落库 | 约 20 µs/条，不占业务线程 |

对比一次跨网络的 MySQL 往返（毫秒级），开销占比在千分之一量级。

**关闭状态**：仅多一次 `if self._writer is None: return`，约 0.1 µs，可视为零成本。

> 上表为设计预估，实现后须用 `tests/bench_sql_log.py` 实测并回填真实数值。

---

## 10. 脱敏与截断

### 10.1 三级参数记录

| 级别 | 行为 |
|---|---|
| `none` | 只记录参数个数，不记录参数内容 |
| `masked`（默认） | 记录参数，敏感字段值替换为 `***`，单值超 200 字符截断 |
| `full` | 原样记录，仅供本机调试，禁止用于生产 |

### 10.2 `masked` 的处理规则

1. **字段名匹配**：从 SQL 中用正则提取列名（`INSERT INTO t (a, b, ...)`、`UPDATE t SET a = ?`、`WHERE a = ?`），命中敏感词的位置对应参数替换为 `***`。
2. **敏感词表**：`password`、`passwd`、`pwd`、`token`、`secret`、`apikey`、`api_key`、`access_key`、`private_key`、`credential`、`cert`、`phone`、`mobile`、`id_card`、`idcard`、`bank_card`、`pan`、`cvv`。
3. **SQL 内联字面量兜底**：正则替换 `IDENTIFIED BY '...'`、`PASSWORD('...')`、`SET PASSWORD ... = '...'` 中的明文。
4. **长度截断**：单值 > 200 字符截断加省略标记；`params` 整体 > 4000 字符截断；复用现有的 `truncate_params_for_log` 思路。

### 10.3 必须承认的局限

字段名匹配依赖正则从 SQL 推断列顺序，遇到以下情况会失效：

- 存储过程参数
- 动态拼接的列名
- 无法解析的复杂表达式

因此 `masked` 是**尽力而为**的防护，不是安全保证。文档中必须明确写出这一点，避免使用者误以为"开了脱敏就不怕泄密"。

### 10.4 其他安全问题

- 日志库文件本身**不加密**，Windows 下也无法设置类 Unix 的 `0600` 权限。文档需提示：日志目录不要放在共享目录，不要提交进版本库。
- 建议在项目根的 `.gitignore` 中默认忽略 `logs/`。

---

## 11. 与现有代码的集成点

| 位置 | 改动 |
|---|---|
| `__init__` 末尾 | 在**数据库连接成功之后**初始化 writer（连接失败就不该产生日志） |
| `execute()` | 入口记录 `start` 与原始 `sql`（判断是否 `.sql` 文件路径）；`try` 结束时组装 record；成功/失败两条路径都要记 |
| `execute()` 的批量分支 | 计算 `batch_size = len(params)`，只产生 **1 条** 日志，不按记录数展开 |
| `_handle_connection_error` | 重试路径已有 `retry_count`，透传给 record 的 `retry` 字段 |
| `close()` | 在把 `mycursor`/`mydb` 置 `None` **之前**调用 `writer.flush()`，并释放引用计数 |
| `__del__` | 不依赖（见 8.5） |
| `tools/sql_log.py` | 新增：`classify_sql` / `mask_params` / `SqlLogWriter` / `resolve_config` |
| `tools/__init__.py` | 导出必要符号 |
| `executor.py` 顶部 | 引入 `tools.sql_log`，注意避免循环导入 |

### 11.1 `execute()` 改动示意

```python
def execute(self, sql, params=None, commit=False, self_close=False, retry_count=0):
    raw_sql = sql                                    # 保留原值，判断是否为文件路径
    try:
        sql = resolve_sql(sql)
    except Exception:
        self.close()
        raise
    # ... 占位符预检（不变）...

    logger = self._sql_logger                        # None = 未开启
    start = time.perf_counter() if logger else 0.0   # 关闭时零成本
    batch_size = len(params) if isinstance(params, list) and ... else None
    error = None

    try:
        # ... 原有执行逻辑，完全不变 ...
    except Exception as e:
        error = e
        if self._handle_connection_error(...):
            return self.execute(sql, params, commit, self_close, retry_count=1)
    finally:
        if logger:                                   # 关键：只在这里花时间
            logger.record(
                start=start, sql=sql, raw_sql=raw_sql, params=params,
                method="execute", batch_size=batch_size,
                error=error, retry=retry_count, rowcount=rowcount_local,
            )
    # ... rowcount / self_close 逻辑（不变）...
```

**注意点**：`rowcount` 必须在 `close()` 之前读取，而日志记录也必须拿到 rowcount——因此把 record 放在 `finally` 里，且在 `self_close` 分支之前完成。

---

## 12. 边界与失败处理

| 场景 | 行为 |
|---|---|
| 日志目录不存在 | 自动创建；创建失败则禁用日志并输出一次 WARNING |
| 目录不可写 | 禁用日志，WARNING，业务 SQL 不受影响 |
| WAL 未生效（网络盘） | 降级为 `DELETE` 模式运行，输出一次 WARNING 说明性能下降 |
| 日志库损坏/被占用 | 该批丢弃并计数；连续失败 5 次后自动禁用日志 |
| 队列满 | 丢弃新记录并累计计数，下次成功时汇总输出一条 WARNING |
| 磁盘写满 | 同"日志库损坏" |
| 日志模块内部抛出任何异常 | 一律 `except Exception: pass`，绝不向外传播 |
| `dict_cursor=True` | 无影响，日志与游标类型无关 |
| `self_close=True` | 先 flush 日志，再关闭连接 |
| 占位符预检失败（未真正执行） | 不记录，因为 SQL 没有发往数据库 |
| 连接失败（重连失败后抛异常） | 记录，`success=0`，`error_type` 为对应异常 |

**核心约束**：`record()` 返回 `None`，不返回值、不抛异常。它的唯一可观察副作用是数据库里多一行（或没有）。

---

## 13. 测试计划

新增 `tests/test_sql_log.py`，覆盖：

### 13.1 开关
- 默认（不设环境变量）→ 不创建任何文件，`execute` 行为与改造前一致
- `sql_log=False` 覆盖环境变量的 `on`
- `sql_log=True` + 自定义目录 → 在指定目录生成 `sql_log.db`

### 13.2 分类
- 前导行注释 `--`、`#` → 正确识别真实动词
- 前导块注释 `/* */`、MySQL 版本注释 `/*!...*/`
- CTE：`WITH ... SELECT` → `SELECT`；`WITH ... DELETE` → `DELETE`
- 大小写混写 `select` / `SeLeCt`
- `START TRANSACTION` → `TCL`
- 未知语句 → `OTHER`
- 空 SQL / 纯注释 → `OTHER`，不崩

### 13.3 脱敏
- `INSERT INTO users(password, name) VALUES(%s,%s)` → 第一个参数为 `***`
- `UPDATE users SET token = %s` → 参数为 `***`
- `GRANT ... IDENTIFIED BY 'xxx'` → SQL 文本中明文被替换
- `full` 级别下原样记录
- `none` 级别下不记录参数内容

### 13.4 批量与截断
- `executemany` 10 万条 → **只有 1 行记录**，`batch_size=100000`
- 超长 SQL（> 4000 字符）→ 截断且标记
- 超长参数单值 → 截断

### 13.5 并发
- 4 进程 × 400 条 → 1600 行，无丢失（对照第 9.3 节的方法）
- 多线程同时执行 → 无 `database is locked` 逃逸到业务层

### 13.6 失败隔离
- 把 `sql_log_dir` 指向非法路径 → `execute` 仍返回正确 rowcount
- 运行中删除/锁定数据库文件 → 业务 SQL 不受影响，日志自动禁用
- 日志连续失败后不再反复重试

### 13.7 重试
- 模拟连接断开 → 产生 2 条记录，`retry` 分别为 0 和 1

### 13.8 生命周期
- `close()` 后队列数据已落库（查询行数）
- `self_close=True` 时同样落库
- 进程退出（`atexit`）后数据完整

### 13.9 保留策略
- 预置 8 天前数据 + `KEEP_DAYS=7` → 初始化后旧数据被清理
- `KEEP_DAYS=0` → 不清理

### 13.10 性能回归
`tests/bench_sql_log.py`（手工运行，不进 CI）：分别测量开关关闭/开启时 `execute` 的平均耗时，输出对照表，回归时对比第 9.4 节的预算。

---

## 14. 实施步骤

| 步骤 | 内容 | 产出 |
|---|---|---|
| 1 | 新增 `lazy_mysql/tools/sql_log.py`：配置解析、`classify_sql`、脱敏、截断、`SqlLogWriter` | 可独立单测的纯逻辑 |
| 2 | 补 `tests/test_sql_log.py` 的 13.1 ~ 13.4（开关、分类、脱敏、批量） | 分类与脱敏正确性确认 |
| 3 | 接入 `executor.py`：`__init__` / `execute` / `close` | 端到端可用 |
| 4 | 补 13.5 ~ 13.9（并发、失败隔离、重试、生命周期、保留） | 鲁棒性确认 |
| 5 | 跑 `tests/bench_sql_log.py`，回填第 9.4 节真实数值 | 性能结论 |
| 6 | 更新 `docs/SQL_LOG.md`（去掉"设计方案"标记）、`README.md`、`docs/CONNECTION.md` 的环境变量表 | 文档同步 |

预计改动文件：新增 2 个，修改 4 个（`executor.py`、`tools/__init__.py`、`README.md`、`docs/CONNECTION.md`）。

---

## 15. 已知限制汇总

1. WAL 不支持网络共享盘（NFS/SMB）。检测到则降级为 `DELETE` 模式，性能下降但仍可用。
2. Windows 下无法对日志文件设置访问权限，同机其他用户可能读取日志内容。
3. `masked` 脱敏是尽力而为，动态列名、存储过程参数可能漏掉。
4. `duration_ms` 不含结果集取回时间。
5. 多语句 SQL 只按首条语句分类。
6. 只记录经 `SQLExecutor` 的语句；直接操作 `executor.mycursor` 不会被记录。
7. 进程被强杀或断电时，最多丢失队列中未提交的数据（约 200 ms 或 100 条以内）。
8. 日志库不加密、不提供防篡改能力，不能作为合规审计依据。
9. `.db` / `-wal` / `-shm` 三个文件需一起备份，单独复制 `.db` 可能丢失最近数据。

---

## 附录 A：方案演进与对比记录

本附录记录方案设计过程中讨论过的四种形态及其取舍，供后续回溯。以下数据均来自第 9.1 节所述环境。

### A.1 四个候选方案

| 方案 | 形态 | 结论 |
|---|---|---|
| 方案一 | 按类别拆分多个文本文件（`select.log` / `delete.log` / `all.log`） | 否决 |
| 方案二 | 单一文本文件 + 用字段区分类别 | 否决 |
| 方案三 | 本地 SQLite 数据库 | **采纳** |
| 方案四 | 文本文件轮转 / 每条 SQL 一个文件（控制单文件记录数） | 否决 |

### A.2 方案一（分类文件）为什么被否决

最初的设想是"分类保存"字面化为"分类文件"：

```
logs/sql/
├── all-2026-11-28.log
├── select-2026-11-28.log
├── write-2026-11-28.log
└── ddl-2026-11-28.log
```

否决理由：

1. **文件句柄成倍增加**，每个类别都要维护一个打开的文件，热路径上开销更高。
2. **分类信息与文件名耦合**：一旦发现分类规则需要调整（例如把 `SHOW` 从 `SELECT` 拆出去），历史文件全部失效，无法重算。
3. **破坏事务链路**：一个事务里的 `DELETE` 和 `INSERT` 落到两个文件，事后无法按时间还原完整操作序列。这个问题不解决，分类日志的审计价值几乎没有。
4. 用户明确表示"日志只是辅助"，不愿为此承担复杂度。

**保留的合理内核**：分类本身是有价值的，只是不该用文件名承载。最终改为在记录里加 `category` 列，查询时筛选，效果等价而成本更低。

### A.3 方案二（单一文本文件）为什么被否决

方案一被简化后剩下单一文件：

```
logs/all-2026-11-28.log     # JSONL，每行带 category 字段
```

筛选依然方便：

```bash
grep '"category": "DELETE"' all-2026-11-28.log
```

这个方案本身是对的，**在单进程场景下甚至是最优解**（缓冲写入仅 2.28 µs/条，比 SQLite 还快）。但有两个无法绕过的问题：

1. **多进程并发写入会静默丢数据**。第 9.3 节实测：4 进程 1600 条只写入 919 条，丢失 42%，且无任何报错、无破损行。这是致命的——日志的价值在于"缺了能被发现"，而这里缺失是不可见的。
2. **无法结构化查询**。"最近 7 天 UPDATE 的平均耗时""哪个表的 DELETE 最多"这类问题，靠 grep 和 awk 拼凑，每次都重写一遍。

补充说明：文本并发丢数据是 Windows 上的实测现象。Linux 下小块 `O_APPEND` 追加通常具有原子性，同一测试很可能复现不出来。**这恰恰意味着：如果只在 Ubuntu 服务器上验证，会得出"文本方案没问题"的错误结论，直到部署到 Windows 客户端才暴露。**

### A.4 方案三（SQLite）的关键前提

SQLite 解决了并发一致性（1600/1600）和结构化查询两个问题，且是 Python 标准库，零新增依赖。但它有一个必须说清的前提：

**SQLite 的默认配置性能极差。** 第 9.2 节实测：默认的 `DELETE` + `FULL` 组合逐条提交需要 **7125 µs/条**，比文本文件慢 300 倍，比一次 MySQL 查询还慢好几倍。也就是说，**"直接用 SQLite"和"用好 SQLite"是两个完全不同的方案**，前者会让"日志拖慢主流程"从担心变成事实。

必须同时满足三个配置项才能达到可用性能：

| 配置 | 作用 | 缺失后果 |
|---|---|---|
| `journal_mode=WAL` | 写入改为追加到 `-wal` 文件，读写不互斥 | 退回文件级锁，313 µs → 7125 µs |
| `synchronous=NORMAL` | 提交不强制 fsync，由 checkpoint 统一落盘 | 每次提交仍做 2 次以上 fsync |
| 批量提交（100 条/事务） | 摊薄每次事务的固定开销 | 停留在 91 µs，无法降到 20 µs |

三者齐备后为 19.96 ~ 21.85 µs/条，与"每条 flush 的文本写入"（22.61 µs）持平，同时具备并发安全性。

`NORMAL` 的安全代价需要说明清楚：它保证**不会写坏数据库**，最坏情况是断电瞬间丢失最后几秒已提交的事务。对辅助日志而言这个代价可以接受——这正是它适合本场景的原因，而不是因为它"性能更好所以更危险"。

### A.5 方案四（文本轮转 / 每条 SQL 一个文件）为什么被否决

方案三之外还提出过一种设想：**用文本写入，控制单个文件最多 100 条记录**，理由是"文件小、便于查看、不依赖数据库"。这个提法有两种可能的理解，都做了实测。

#### A.5.1 两种理解

1. **每条 SQL 一个文件**：`sql-000001.log`、`sql-000002.log`……每个文件 1 条记录
2. **轮转文件**：每写满 100 条就换一个新文件，`part-00000.log`、`part-00001.log`……

注意这两者是矛盾的：如果每条 SQL 独占一个文件，那"最多 100 条记录"就无从谈起。因此按两种理解分别测量。

#### A.5.2 单进程实测（2000 条，每条 314 字节）

| 方案 | 每条开销 | 产生文件数 | 相对单文件 |
|---|---|---|---|
| 单文件，纯缓冲写入（不 flush） | **1.52 µs** | 1 | 1× |
| 单文件，每 100 条 flush | 1.55 µs | 1 | 1× |
| SQLite WAL + 批量 100（方案三对照） | 22.11 µs | 3 | 15× |
| **轮转文件，每 100 条一个文件（缓冲写）** | **19.88 µs** | 20 | 13× |
| 轮转文件，每 100 条一个文件（每条 flush） | 39.41 µs | 20 | 26× |
| **每条 SQL 一个文件** | **1841.29 µs** | 2000 | 1200× |

补充一组：在**同一个目录里已有 2 万个文件**的情况下再写 2000 个新文件，开销为 1773.78 µs/条——几乎与空目录时相同。也就是说，这个开销不随目录膨胀而显著恶化，但 1.8 毫秒/条的绝对值已经不可接受。

#### A.5.3 为什么轮转会慢这么多

文本写入之所以能达到 1.52 µs，唯一原因是：**只做同一文件内的顺序追加，让缓冲区攒够后一次性交给内核**。这个量级基本等价于一次 `memcpy`。

一旦引入"每 100 条换一个文件"，立刻慢 13 倍。因为每次换文件都要付出三步固定成本：

- `open()`：一次系统调用，涉及目录元数据的创建
- 建立新 inode、分配磁盘块
- `close()`：另一次系统调用，可能触发文件系统元数据回写

**换文件的频率才是决定因素，缓冲区大小不是。** 每次 `open()+close()` 的成本比一次 `write()` 高两个数量级；攒多少条记录到缓冲区，只影响 `write()` 的调用次数，完全不影响打开关闭文件的次数。

"每条 SQL 一个文件"把这个成本放大到极致：2000 条 → 2000 次 open/close → 3.7 秒，**平均每条 1.8 毫秒，比一次 MySQL 查询还慢一个量级**。这个方案不仅不快，反而是所有候选里最慢的一个。

#### A.5.4 多进程场景的补充测量

为验证"轮转在并发下是否更划算"，用 4 进程 × 每个 500 条做对照：

| 方案 | 总墙钟 | 每进程每文件 |
|---|---|---|
| 每进程一个文件，缓冲 100 条 | 336.7 ms | 1 个 |
| 每进程各自轮转，每 100 条一个文件 | 299.3 ms | 20 个 |

> ⚠️ 这组数据包含 `multiprocessing` 的进程启动开销（Windows 用 `spawn`，每个子进程都要重新 import），**绝对值不能与 A.5.2 的单进程数据直接比较**，只能用于这两者之间的相对比较。

相对比较的结论：两者差距在噪声范围内，轮转的额外开销被进程启动成本淹没了。因此**不能说"并发下轮转更划算"**，只能说"在并发场景下，主导成本是进程启动和总写入量，轮转与否不改变量级"。

另外，并发下的轮转还有一个未被数据体现的工程代价：多个进程要生成互不冲突的文件名（本次测试用 `worker_id * 1000 + 序号` 规避），实际实现必须引入 pid + 递增序号 + 可能的锁，复杂度显著上升。

#### A.5.5 事后维护成本

除了写入速度，每条 SQL 一个文件还有一系列与性能无关、但更致命的代价：

- 每天 10 万条 SQL → 10 万个文件。备份、同步、批量删除全部瘫痪；Windows 资源管理器打开该目录会长时间无响应。
- Windows 下杀毒软件会逐个扫描新建文件，实测速度还会进一步下降。
- 想执行"今天有哪些 DELETE"这类查询，需要遍历目录下全部文件才能回答，无法用一次筛选解决。

#### A.5.6 结论

| 问题 | 答案 |
|---|---|
| 每条 SQL 一个文件是否最快？ | **最慢**。1841 µs/条，是所有候选方案的 1000 倍以上 |
| 每 100 条轮转一个文件是否最快？ | **不是**。19.88 µs，比不轮转慢 13 倍，仅与 SQLite 持平 |
| 什么形态的文本写入最快？ | 单文件顺序追加、不轮转（1.52 µs）——但它正是 A.3 中被否决的形态，多进程下会静默丢 42% 数据 |

关键判断：**文本方案若要支持并发或控制文件大小，任一项都会把开销推到 20 µs 左右；而这个档位上，SQLite 同样做到 22 µs，还额外提供并发安全和结构化查询能力。在 20 µs 这一档，文本方案没有任何优势。**

如果确实要用文本，唯一可接受的形态是**每进程一个文件、按天轮转**（`sql-<pid>-2026-11-28.log`）：一天只 `open()` 一次，开销可忽略，同时天然限制了单文件大小。代价是文件按进程零散分布，跨文件查询需自行归并。

### A.6 关于"统计耗时和 rowcount 是否影响性能"

讨论中曾担心记录 `duration_ms` 和 `rowcount` 会带来额外开销，结论是**不会**：

- `time.perf_counter()` 是读取一次高精度计数器，两次调用合计在微秒以下量级；而一次 MySQL 往返是毫秒级，占比不到千分之一。
- `rowcount` 是零成本——`executor.py:279` 已经在读取：

  ```python
  rowcount = self.mycursor.rowcount if self.mycursor is not None else -1
  ```

  日志只是复用这个已有的局部变量，不额外访问数据库、不发额外命令。

真正影响性能的是另外三件事，与"要不要统计"无关：

1. SQL 与 params 的序列化（10 万条批量参数的 JSON 转换可达数十毫秒）→ 靠超长截断兜住
2. 正则脱敏对超长 SQL 的重复扫描 → 靠限制 SQL 长度兜住
3. 磁盘 write/fsync → 靠后台线程 + 批量提交兜住

### A.7 关于是否提供 `on_sql_log` 回调

曾提出在环境变量之外支持 `on_sql_log=callable` 钩子，让使用者接管日志去向（例如接 loguru / ELK）。**最终决定不提供**，理由：

1. 用户的目标是"给自己的项目加一个辅助功能"，不是构建通用日志框架；回调属于提前抽象。
2. 文件夹参数（`sql_log_dir`）已经覆盖了绝大多数使用场景，无需写代码。
3. 每增加一个扩展点，就需要维护它的契约、文档和测试，与"日志只是辅助"的定位不符。

如果未来确有需求，回调可以作为纯增量特性加入，不影响现有设计。

### A.8 关于环境变量的数量

讨论中曾列出 4 个必配项（开关 / 目录 / 拆分策略 / 参数级别）。随着方案从"分类文件"收敛到"单一 SQLite 库"，`拆分策略` 这一项失去意义（不再拆分文件，改为 `category` 字段），予以删除。

最终保留 4 个：`SQL_LOG`（开关）、`SQL_LOG_DIR`（目录）、`SQL_LOG_KEEP_DAYS`（保留天数）、`SQL_LOG_PARAMS`（脱敏级别）。后两个有合理默认值，日常使用只需关心前两个。

### A.9 关键决策一览

| 决策 | 结论 | 主要理由 |
|---|---|---|
| 采集点位置 | 只在 `SQLExecutor.execute()` | 所有 CRUD 都汇聚于此，一处改动全覆盖 |
| 存储形态 | 单一 SQLite 数据库 | 并发安全 + 可结构化查询 + 零依赖 |
| 分类载体 | 记录字段，非文件名 | 可重算、不破坏事务链路 |
| 写入模型 | 队列 + 后台线程批量提交 | 业务线程开销降到约 1 µs |
| 性能关键 | WAL + NORMAL + 批量 | 决定是 20 µs 还是 7125 µs |
| 扩展点 | 不提供回调 | 与"辅助功能"定位相符，避免过度设计 |
| 文件轮转/每条一文件 | 否决 | 换文件频率决定开销；每条一文件 1841 µs、每 100 条轮转 19.88 µs，均不优于 SQLite |
| 失败策略 | 全部吞掉，连续失败自动禁用 | 日志绝不能影响业务 SQL |

---

## 附录 B：为什么必须 WAL，普通模式慢在哪

### `journal_mode` 在做什么

数据库引擎要在"改了一半时断电"的情况下保证一致性，就必须能在崩溃后回滚。两种实现方式：

**`DELETE`（默认）**：修改某页前，先把原始页复制到临时日志文件，再直接改主库。提交时删除日志、强制刷盘。**锁的粒度是数据库级**——一个进程在写，其他进程读写都要等。

**`WAL`（Write-Ahead Logging）**：改动先追加到 `xxx.db-wal`，主库文件保持不动；读取时同时看主库和 WAL；后台择机把 WAL 合并回主库（checkpoint）。

WAL 的两个直接收益：

1. 写入变成**顺序追加**，不必反复改写主库中的随机位置，磁盘开销显著降低。
2. **读写不互相阻塞**。多个进程可同时读，写操作进行时别人照样能读。多进程同时写仍然会排队，但排队只发生在提交的那一瞬间。

代价是多了 `-wal` 和 `-shm` 两个文件，且**不能在网络共享盘上工作**。

### `synchronous` 在做什么

控制 fsync 的激进度：

| 取值 | 行为 | 断电后果 |
|---|---|---|
| `FULL`（默认） | 每次提交都 fsync | 最安全，最慢 |
| `NORMAL` | 配合 WAL 时提交只写 WAL，checkpoint 时才真正落盘 | 进程崩溃安全；仅断电可能丢最后几秒 |
| `OFF` | 从不主动刷盘，交给操作系统 | 断电可能整库损坏 |

默认的 `DELETE` + `FULL` 组合，每次提交要做两次以上 fsync。在机械硬盘和 Windows 上，一次 fsync 就是几毫秒——这就是 7125 µs 的来源。它不是 SQLite 慢，而是它在按最严格的方式保证安全。

换成 `WAL` + `NORMAL` 后，一次提交变成"往 WAL 末尾追加一段 + 偶尔刷盘"，降到 91 µs；再叠加批量提交，降到 20 µs。

### 两个容易踩的点

1. **`journal_mode` 的返回值必须检查**：`PRAGMA journal_mode=WAL` 返回的是修改后实际生效的模式。返回 `"delete"` 说明 WAL 没启用（通常是网络盘），此时应当降级并警告，而不是假装一切正常。
2. **两者持久性不同**：`journal_mode` 写进数据库文件头，设一次永久有效；`synchronous` 是**连接级**设置，每个新连接都要重新设，默认永远是 `FULL`。漏设一次，那一批日志就慢回 7 毫秒。

---

## 附录 C：为什么不提供自定义回调

`on_sql_log=callable` 指的是：库每记录一条 SQL，就把一个字典交给使用者提供的函数，由使用者决定写到哪里。用法形如：

```python
def my_hook(record: dict) -> None:
    loguru_logger.info(record["sql"])

SQLExecutor(on_sql_log=my_hook)
```

不提供的原因：

1. **与定位不符**。这是一个辅助功能，不是通用日志框架。使用者需要的是"设个目录就能用"，不是"自己接管写入"。
2. **目录参数已覆盖主场景**。`LAZY_MYSQL_SQL_LOG_DIR` / `sql_log_dir` 无需写任何代码即可启用。
3. **契约成本**。回调意味着要冻结 `record` 字典的字段结构，每加一个字段都是一次兼容性决策；目前还没到这个阶段。
4. 用户已明确表示不需要此特性。

如果将来要加，它可以是纯增量：设了目录走内置写入，传了函数走回调，两者不冲突。

---

## 相关文档

- [数据库连接初始化](CONNECTION.md) — 连接配置与环境变量优先级
- [SQL Utils](SQL_UTILS.md) — `resolve_sql` 对注释的处理
- [FetchConfig 配置指南](FETCH_CONFIG.md) — 查询结果格式