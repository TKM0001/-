"""
Decision-Dashboard 底层工具模块

提供带强力容错机制的 MySQL 数据库执行工具。
所有大模型生成的 SQL 均通过此函数安全执行。
"""

import json
import re
from datetime import date, datetime, time
from typing import Any, Optional

import pymysql


def _serialize_value(val: Any) -> Any:
    """将 MySQL 返回值转换为 JSON 可序列化类型"""
    if isinstance(val, (int, float, str, bool)):
        return val
    if hasattr(val, 'isoformat'):  # date/datetime/time
        return val.isoformat()
    return str(val)


from .config import settings


# ============================================================
# 写操作拦截：危险关键字正则
# ============================================================

_DANGEROUS_PATTERN = re.compile(
    r"\b(" + "|".join(settings.dangerous_keywords) + r")\b",
    re.IGNORECASE,
)


def _get_mysql_connection(db_name: str):
    """
    获取 MySQL 连接（三库模式）

    根据域名称路由到对应的独立数据库：
      - cs      → db_cs
      - sales   → db_sales
      - finance → db_finance

    Args:
        db_name: 域名称 (cs / sales / finance)
    """
    cfg = settings.mysql
    return pymysql.connect(
        host=cfg.host,
        port=cfg.port,
        user=cfg.user,
        password=cfg.password,
        database=cfg.get_db_name(db_name),
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
    )


# ============================================================
# 动态数据库日期范围检测（启动时从 DB 实时获取）
# ============================================================

_DB_DATE_RANGE: Optional[str] = None  # 缓存: 如 "2024-01-01 ~ 2026-03-30 (Q1~Q1)"


def get_current_time_info() -> str:
    """
    获取当前系统时间信息，供 LLM 判断相对时间表达式。

    返回格式:
      "当前系统时间: 2026-04-22 (星期三)
       当前年份: 2026
       当前季度: Q2 (4月~6月)
       当前月份: 4月
       今天日期: 2026-04-22"
    每次调用实时计算，不缓存。
    """
    from datetime import datetime as _dt

    now = _dt.now()
    year = now.year
    month = now.month
    day = now.day
    quarter = f"Q{(month - 1) // 3 + 1}"
    weekdays = ["一", "二", "三", "四", "五", "六", "日"]
    weekday = weekdays[now.weekday()]

    # 季度月份范围
    q_months = {1: "1月~3月", 2: "4月~6月", 3: "7月~9月", 4: "10月~12月"}
    q_num = (month - 1) // 3 + 1

    return (
        f"当前系统时间: {year}-{month:02d}-{day:02d} (星期{weekday})\n"
        f"当前年份: {year}\n"
        f"当前季度: {quarter} ({q_months[q_num]})\n"
        f"当前月份: {month}月\n"
        f"今天日期: {year}-{month:02d}-{day:02d}"
    )


def detect_db_date_range() -> str:
    """
    从所有域数据库中检测实际数据的时间范围。

    返回格式: "2024-01 ~ 2026-03-30 (2024-Q1~2026-Q1)"
    如果所有库都为空，返回 "(empty)"
    """
    global _DB_DATE_RANGE
    if _DB_DATE_RANGE is not None:
        return _DB_DATE_RANGE

    all_dates = []
    db_configs = [
        ("sales", "sales_order", "order_date"),
        ("sales", "sales_daily_gmv", "stat_date"),
        ("finance", "finance_revenue", "month"),
        ("cs", "cs_feedback", "feedback_date"),
        ("cs", "cs_ticket", "created_at"),
        ("cs", "cs_claim", "claim_date"),
    ]

    for db_name, table, date_col in db_configs:
        try:
            conn = pymysql.connect(
                host=settings.mysql.host,
                port=settings.mysql.port,
                user=settings.mysql.user,
                password=settings.mysql.password,
                database=settings.mysql.get_db_name(db_name),
                charset="utf8mb4",
            )
            with conn.cursor() as cur:  # 普通 cursor，支持 row[0] 索引访问
                cur.execute(
                    "SELECT TABLE_NAME FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s",
                    (table,),
                )
                if not cur.fetchone():
                    conn.close()
                    continue
                cur.execute(f"SELECT MIN(`{date_col}`), MAX(`{date_col}`) FROM `{table}`")
                row = cur.fetchone()
                if row and row[0] and row[1]:
                    all_dates.append((str(row[0])[:10], str(row[1])[:10]))
            conn.close()
        except Exception:
            pass

    if not all_dates:
        _DB_DATE_RANGE = "(empty)"
        return _DB_DATE_RANGE

    overall_min = min(d[0] for d in all_dates)
    overall_max = max(d[1] for d in all_dates)

    # 提取季度信息
    quarters = set()
    for _, end in all_dates:
        if len(end) >= 7:  # YYYY-MM or YYYY-MM-DD
            month = int(end[5:7])
            q = f"Q{(month - 1) // 3 + 1}"
            year = end[:4]
            quarters.add(f"{year}-{q}")

    q_str = "~".join(sorted(quarters)) if quarters else ""
    result = f"{overall_min} ~ {overall_max}"
    if q_str:
        result += f" ({q_str})"

    _DB_DATE_RANGE = result
    return result


def safe_execute(db_name: str, sql_query: str) -> str:
    """
    带强力容错机制的 MySQL 数据库查询执行工具。

    Args:
        db_name:   域名称（cs / sales / finance）
        sql_query: 待执行的 SQL 语句（通常由 LLM 生成）

    Returns:
        成功 -> JSON 字符串（列名+数据组合）
        失败 -> 以 "SQL_ERROR:" 或 "SECURITY_WARNING:" 为前缀的错误信息
    """
    cleaned = sql_query.strip()
    if not cleaned:
        return "SQL_ERROR: SQL 查询语句为空"

    # ---- 1. 写操作安全拦截 ----
    matched = _DANGEROUS_PATTERN.findall(cleaned)
    if matched:
        return (
            f"SECURITY_WARNING: 检测到写操作关键字 {matched}。"
            f"出于安全考虑，本工具仅支持 SELECT 查询，"
            f"请将 SQL 改为只读查询语句后重试。"
        )

    # ---- 2. 列名预校验：检测中文列名/别名 ----
    _CHINESE_COL_PATTERN = re.compile(
        r"(?:SELECT|FROM|WHERE|JOIN|ON|GROUP\s+BY|ORDER\s+BY|HAVING|AS)\s+[\w.]*([\u4e00-\u9fff]+)",
        re.IGNORECASE,
    )
    chinese_match = _CHINESE_COL_PATTERN.findall(cleaned)
    if chinese_match:
        return (
            f"SQL_ERROR: SQL 中检测到中文字段名 {chinese_match}。"
            f"数据库字段全部为英文（如 feedback_date, claim_no, total_amount），"
            f"请使用英文字段名重写此 SQL。"
        )

    # ---- 3. 执行与容错（游标层硬限，防止 OOM）----
    try:
        with _get_mysql_connection(db_name) as conn:
            with conn.cursor() as cursor:
                cursor.execute(cleaned)

                if cursor.description is None:
                    return json.dumps(
                        {"message": "执行成功（无返回结果集）"},
                        ensure_ascii=False,
                    )

                # 游标层面硬限：用 fetchmany 替代 fetchall
                limit = settings.sql_result_limit
                rows = cursor.fetchmany(limit)
                has_more = len(rows) == limit and cursor.fetchone() is not None
                cursor.close()

                if not rows:
                    return json.dumps(
                        {"message": "查询成功（无匹配记录）"},
                        ensure_ascii=False,
                    )

                # 转换 Decimal 等不可序列化类型
                result = [
                    {k: _serialize_value(v) for k, v in row.items()}
                    for row in rows
                ]

                if has_more:
                    warning = (
                        f"结果已截断至 {limit} 条（数据库中存在更多记录），"
                        f"如需全量分析请使用聚合函数 GROUP BY"
                    )
                    return json.dumps(
                        {"data": result, "_warning": warning},
                        ensure_ascii=False,
                    )

                return json.dumps({"data": result}, ensure_ascii=False)

    except pymysql.Error as e:
        return f"SQL_ERROR: {type(e).__name__}: {str(e)}"
    except Exception as e:
        return f"SQL_ERROR: UnexpectedError: {str(e)}"


# 兼容旧导入名
safe_execute_sqlite = safe_execute
