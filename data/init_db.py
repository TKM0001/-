"""
Decision-Dashboard 数据初始化脚本（小型企业真实数据模式）

设计目标：
  - 模拟一家年营收约 2000~4000 万的小型电商/零售企业
  - 数据范围：2024-Q1 ～ 2026-Q1（覆盖约 2 年 + 1 季度）
  - 每张表 100～200 条记录，数值贴近真实小型企业经营规模
  - 删除旧库后全新重建（幂等：重复执行不报错）

三库结构：
  - db_cs      → cs_feedback(反馈), cs_ticket(工单), cs_claim(理赔)
  - db_sales   → sales_order(订单), sales_daily_gmv(每日GMV)
  - db_finance → finance_revenue(营收), finance_cost(成本), finance_profit(利润)

用法：
  python data/init_db.py
"""

import random
from datetime import date, timedelta

import pymysql


# ============================================================
# 全局配置 — 小型企业真实参数
# ============================================================

DB_CONFIG = {
    "host": "localhost",
    "port": 3306,
    "user": "root",
    "password": "123456",
    "charset": "utf8mb4",
}

DATABASES = {
    "cs": "db_cs",
    "sales": "db_sales",
    "finance": "db_finance",
}

# ---- 小型企业数据量控制 ----
RECORDS = {
    "cs_feedback": 150,
    "cs_ticket": 180,
    "cs_claim": 100,
    "sales_order": 200,
    "sales_daily_gmv": 180,       # 约 24 个月 × ~7.5 天/月抽样
    "finance_revenue": 25,         # 25 个月
    "finance_cost": 25,
    "finance_profit": 25,
}

# ---- 季度定义（2024-Q1 到 2026-Q1）----
QUARTERS = [
    # (quarter_label, [(month_str, year, month_num)])
    ("Q1", [("01", 2024, 1), ("02", 2024, 2), ("03", 2024, 3)]),
    ("Q2", [("04", 2024, 4), ("05", 2024, 5), ("06", 2024, 6)]),
    ("Q3", [("07", 2024, 7), ("08", 2024, 8), ("09", 2024, 9)]),
    ("Q4", [("10", 2024, 10), ("11", 2024, 11), ("12", 2024, 12)]),
    ("Q1", [("01", 2025, 1), ("02", 2025, 2), ("03", 2025, 3)]),
    ("Q2", [("04", 2025, 4), ("05", 2025, 5), ("06", 2025, 6)]),
    ("Q3", [("07", 2025, 7), ("08", 2025, 8), ("09", 2025, 9)]),
    ("Q4", [("10", 2025, 10), ("11", 2025, 11), ("12", 2025, 12)]),
    ("Q1", [("01", 2026, 1), ("02", 2026, 2), ("03", 2026, 3)]),
]

# ---- 季度标签到月份映射（用于生成随机日期）----
_Q_MONTHS = {}
for q_label, months in QUARTERS:
    key = q_label  # 如 "Q1"
    if key not in _Q_MONTHS:
        _Q_MONTHS[key] = []
    _Q_MONTHS[key].extend(months)


def get_quarter_months(q_label: str, year: int):
    """返回 (month_str, year, month_num) 列表"""
    result = []
    for ql, months in QUARTERS:
        if ql == q_label:
            for m in months:
                if m[1] == year:
                    result.append(m)
    return result


# ---- 小型企业真实数值范围 ----
class BizParams:
    """小型电商/零售企业的业务参数基线"""

    # 客服域
    SAT_SCORE_BASE = 4.0          # 均值满意度（小型企业服务较好）
    SAT_SCORE_STD = 0.6           # 标准差
    TICKET_RESOLVE_HOURS = (2, 48)  # 工单解决时长
    CLAIM_AMOUNT = (50, 3000)     # 理赔金额（元）
    CLAIM_PROCESS_DAYS = (1, 10)  # 理赔处理天数

    # 销售域 — 小型企业日GMV 3万~15万，客单价 80~500
    ORDER_AMOUNT = (68, 2800)     # 单笔订单金额
    DAILY_GMV_BASE = 55000        # 日均GMV基数
    UNIT_PRICE_RANGE = (28, 650)  # 单价范围
    QTY_RANGE = (1, 8)            # 购买数量
    CONVERSION_RATE = (0.018, 0.065)  # 转化率
    DAILY_ORDERS_BASE = 85        # 日均订单基数

    # 财务域 — 月营收 150万~350万的小型企业
    MONTHLY_REVENUE_BASE = 2200000   # 月营收基数
    MARGIN_RATE = (0.12, 0.28)      # 净利率范围
    COGS_RATIO = (0.52, 0.68)       # 销售成本占比
    MKT_RATIO = (0.08, 0.18)         # 营销费用占比
    HR_RATIO = (0.10, 0.20)          # 人力成本占比


# ---- 季节性系数（模拟淡旺季）----
SEASONALITY = {
    # (year, quarter): gmv_multiplier, order_multiplier
    (2024, "Q1"): (0.85, 0.88),   # 春节淡季
    (2024, "Q2"): (0.92, 0.93),
    (2024, "Q3"): (0.95, 0.94),
    (2024, "Q4"): (1.35, 1.32),   # 双11/年终旺季
    (2025, "Q1"): (0.90, 0.91),
    (2025, "Q2"): (1.00, 1.00),
    (2025, "Q3"): (1.02, 1.01),
    (2025, "Q4"): (1.42, 1.38),   # 旺季增长
    (2026, "Q1"): (0.95, 0.94),   # 最新一季度略高于去年同期
}


def get_season_factor(year: int, q: str) -> tuple:
    return SEASONALITY.get((year, q), (1.0, 1.0))


# ---- 品类与渠道分布（小型企业典型）----
PRODUCT_CATS = {
    "电子产品": 0.16,
    "家居用品": 0.18,
    "服装鞋帽": 0.22,
    "食品饮料": 0.14,
    "美妆护肤": 0.13,
    "运动户外": 0.09,
    "图书文具": 0.08,
}

CHANNELS = {"线上": 0.62, "线下": 0.25, "分销": 0.13}
CHANNEL_WEIGHTS = list(CHANNELS.values())
CHANNEL_NAMES = list(CHANNELS.keys())

CAT_WEIGHTS = list(PRODUCT_CATS.values())
CAT_NAMES = list(PRODUCT_CATS.keys())

CS_CATEGORIES_FB = ["产品质量", "物流配送", "售后服务", "价格投诉", "其他"]
CS_CATEGORIES_TK = ["售后咨询", "退换货", "投诉建议", "技术支持", "账务问题"]
CLAIM_TYPES = ["包装破损", "商品损坏", "发错货", "丢失", "质量问题", "其他"]


# ============================================================
# 数据库连接
# ============================================================

def get_root_conn():
    return pymysql.connect(**DB_CONFIG)


def get_conn(db_name: str):
    cfg = dict(DB_CONFIG)
    cfg["database"] = DATABASES[db_name]
    return pymysql.connect(**cfg)


def row_count(cursor, table: str) -> int:
    cursor.execute(f"SELECT COUNT(*) FROM `{table}`")
    return cursor.fetchone()[0]


# ============================================================
# DDL 建表语句
# ============================================================

CS_DDL = """
CREATE TABLE IF NOT EXISTS `cs_feedback` (
    `id` INT AUTO_INCREMENT PRIMARY KEY,
    `feedback_date` DATE NOT NULL,
    `customer_id` VARCHAR(20) NOT NULL,
    `category` VARCHAR(20) NOT NULL COMMENT '产品质量|物流配送|售后服务|价格投诉|其他',
    `satisfaction_score` DECIMAL(2,1) NOT NULL,
    `sentiment` VARCHAR(10) DEFAULT '中性',
    `detail` TEXT,
    `quarter` VARCHAR(8) NOT NULL COMMENT '如 2024-Q1',
    `created_at` TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_quarter (`quarter`),
    INDEX idx_category (`category`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `cs_ticket` (
    `id` INT AUTO_INCREMENT PRIMARY KEY,
    `ticket_no` VARCHAR(30) UNIQUE NOT NULL,
    `created_at` DATE NOT NULL,
    `customer_id` VARCHAR(20) NOT NULL,
    `priority` VARCHAR(5) DEFAULT '中' COMMENT '高|中|低',
    `status` VARCHAR(10) DEFAULT '处理中',
    `category` VARCHAR(30) NOT NULL,
    `assignee` VARCHAR(20),
    `resolve_hours` DECIMAL(6,1),
    `quarter` VARCHAR(8) NOT NULL,
    INDEX idx_quarter (`quarter`),
    INDEX idx_status (`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `cs_claim` (
    `id` INT AUTO_INCREMENT PRIMARY KEY,
    `claim_no` VARCHAR(30) UNIQUE NOT NULL,
    `order_ref` VARCHAR(30) NOT NULL,
    `claim_date` DATE NOT NULL,
    `claim_type` VARCHAR(20) NOT NULL,
    `claim_amount` DECIMAL(12,2) NOT NULL,
    `status` VARCHAR(10) DEFAULT '审核中',
    `process_days` DECIMAL(5,1),
    `quarter` VARCHAR(8) NOT NULL,
    INDEX idx_quarter (`quarter`),
    INDEX idx_claim_type (`claim_type`),
    INDEX idx_amount (`claim_amount`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

SALES_DDL = """
CREATE TABLE IF NOT EXISTS `sales_order` (
    `id` INT AUTO_INCREMENT PRIMARY KEY,
    `order_no` VARCHAR(30) UNIQUE NOT NULL,
    `order_date` DATE NOT NULL,
    `customer_id` VARCHAR(20) NOT NULL,
    `product_category` VARCHAR(30) NOT NULL,
    `product_name` VARCHAR(50),
    `quantity` INT NOT NULL DEFAULT 1,
    `unit_price` DECIMAL(12,2) NOT NULL,
    `total_amount` DECIMAL(14,2) NOT NULL,
    `channel` VARCHAR(10) DEFAULT '线上',
    `status` VARCHAR(10) DEFAULT '已完成',
    `quarter` VARCHAR(8) NOT NULL,
    INDEX idx_quarter (`quarter`),
    INDEX idx_channel (`channel`),
    INDEX idx_order_date (`order_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `sales_daily_gmv` (
    `id` INT AUTO_INCREMENT PRIMARY KEY,
    `stat_date` DATE NOT NULL UNIQUE,
    `gmv` DECIMAL(14,2) NOT NULL,
    `order_count` INT NOT NULL,
    `avg_order_value` DECIMAL(12,2),
    `conversion_rate` DECIMAL(5,4),
    `new_user_count` INT DEFAULT 0,
    `returning_user_count` INT DEFAULT 0,
    `quarter` VARCHAR(8) NOT NULL,
    INDEX idx_quarter (`quarter`),
    INDEX idx_stat_date (`stat_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

FINANCE_DDL = """
CREATE TABLE IF NOT EXISTS `finance_revenue` (
    `id` INT AUTO_INCREMENT PRIMARY KEY,
    `month` VARCHAR(10) NOT NULL UNIQUE,
    `total_revenue` DECIMAL(16,2) NOT NULL,
    `product_sales` DECIMAL(14,2) NOT NULL,
    `service_revenue` DECIMAL(12,2) DEFAULT 0,
    `other_revenue` DECIMAL(12,2) DEFAULT 0,
    `yoy_growth` DECIMAL(6,4),
    `quarter` VARCHAR(8) NOT NULL,
    INDEX idx_quarter (`quarter`),
    UNIQUE KEY uk_month (`month`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `finance_cost` (
    `id` INT AUTO_INCREMENT PRIMARY KEY,
    `month` VARCHAR(10) NOT NULL UNIQUE,
    `total_cost` DECIMAL(16,2) NOT NULL,
    `cogs` DECIMAL(14,2) NOT NULL,
    `marketing_cost` DECIMAL(12,2) DEFAULT 0,
    `personnel_cost` DECIMAL(12,2) DEFAULT 0,
    `operations_cost` DECIMAL(12,2) DEFAULT 0,
    `other_cost` DECIMAL(12,2) DEFAULT 0,
    `quarter` VARCHAR(8) NOT NULL,
    INDEX idx_quarter (`quarter`),
    UNIQUE KEY uk_month (`month`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS `finance_profit` (
    `id` INT AUTO_INCREMENT PRIMARY KEY,
    `month` VARCHAR(10) NOT NULL UNIQUE,
    `revenue` DECIMAL(16,2) NOT NULL,
    `cost` DECIMAL(16,2) NOT NULL,
    `gross_profit` DECIMAL(14,2) NOT NULL,
    `net_profit` DECIMAL(14,2) NOT NULL,
    `profit_margin` DECIMAL(6,4),
    `quarter` VARCHAR(8) NOT NULL,
    INDEX idx_quarter (`quarter`),
    UNIQUE KEY uk_month (`month`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""


# ============================================================
# 随机日期生成器
# ============================================================

def rand_date_in_quarter(year: int, q_label: str) -> str:
    """在指定年+季度内随机取一天"""
    months_map = {
        "Q1": [1, 2, 3], "Q2": [4, 5, 6],
        "Q3": [7, 8, 9], "Q4": [10, 11, 12],
    }
    months = months_map[q_label]
    m = random.choice(months)
    # 根据月份确定最大天数
    if m in (1, 3, 5, 7, 8, 10, 12):
        max_d = 31
    elif m in (4, 6, 9, 11):
        max_d = 30
    else:
        max_d = 28  # 2月简化处理
    d = random.randint(1, max_d)
    return f"{year}-{m:02d}-{d:02d}"


def make_quarter_key(year: int, q: str) -> str:
    return f"{year}-{q}"


# ============================================================
# 客服域数据生成
# ============================================================

def generate_cs_data(conn) -> int:
    total = 0
    with conn.cursor() as cur:
        # --- 反馈 ---
        count_fb = 0
        if row_count(cur, "cs_feedback") == 0:
            # 按 9 个季度分配
            all_quarters = []
            for q_label, months in QUARTERS:
                yr = months[0][1]
                all_quarters.append((yr, q_label))

            per_q = RECORDS["cs_feedback"] // len(all_quarters)

            for yr, q_label in all_quarters:
                qk = make_quarter_key(yr, q_label)
                n = per_q + (random.randint(-5, 5) if count_fb + per_q < RECORDS["cs_feedback"] else 0)
                for _ in range(max(n, 10)):
                    score = round(random.gauss(BizParams.SAT_SCORE_BASE, BizParams.SAT_SCORE_STD), 1)
                    score = max(1.0, min(5.0, score))
                    sent = "正面" if score >= 4.3 else ("负面" if score < 3.3 else "中性")
                    cat = random.choice(CS_CATEGORIES_FB)
                    cur.execute(
                        "INSERT INTO cs_feedback "
                        "(feedback_date, customer_id, category, satisfaction_score, sentiment, detail, quarter) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                        (
                            rand_date_in_quarter(yr, q_label),
                            f"CUST{random.randint(1000, 5800)}",
                            cat, score, sent,
                            f"关于{cat}的反馈-{random.randint(100,999)}",
                            qk,
                        ),
                    )
                    count_fb += 1
                    total += 1
            print(f"  [OK] cs_feedback: {count_fb} 条")
        else:
            print("  [SKIP] cs_feedback 已有数据")

        # --- 工单 ---
        count_tk = 0
        if row_count(cur, "cs_ticket") == 0:
            prios = ["高", "中", "低"]
            stats_tk = ["待处理", "处理中", "已解决", "已关闭"]

            for q_label, months in QUARTERS:
                yr = months[0][1]
                qk = make_quarter_key(yr, q_label)
                n = RECORDS["cs_ticket"] // 9 + random.randint(-3, 8)
                for _ in range(max(n, 12)):
                    cur.execute(
                        "INSERT INTO cs_ticket "
                        "(ticket_no, created_at, customer_id, priority, status, category, assignee, resolve_hours, quarter) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        (
                            f"TK{yr}{random.randint(10000, 99999)}",
                            rand_date_in_quarter(yr, q_label),
                            f"CUST{random.randint(1000, 5800)}",
                            random.choices(prios, weights=[12, 55, 33])[0],
                            random.choices(stats_tk, weights=[8, 15, 52, 25])[0],
                            random.choice(CS_CATEGORIES_TK),
                            f"Agt_{random.randint(1, 8):02d}",
                            round(random.uniform(*BizParams.TICKET_RESOLVE_HOURS), 1),
                            qk,
                        ),
                    )
                    count_tk += 1
                    total += 1
            print(f"  [OK] cs_ticket: {count_tk} 条")
        else:
            print("  [SKIP] cs_ticket 已有数据")

        # --- 理赔 ---
        count_cl = 0
        if row_count(cur, "cs_claim") == 0:
            st_cl = ["审核中", "已批准", "已拒绝", "已赔付"]

            for q_label, months in QUARTERS:
                yr = months[0][1]
                qk = make_quarter_key(yr, q_label)
                n = RECORDS["cs_claim"] // 9 + random.randint(-2, 5)
                for _ in range(max(n, 6)):
                    amt = round(random.uniform(*BizParams.CLAIM_AMOUNT), 2)
                    cur.execute(
                        "INSERT INTO cs_claim "
                        "(claim_no, order_ref, claim_date, claim_type, claim_amount, status, process_days, quarter) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                        (
                            f"CLM{yr}{random.randint(1000, 9999)}",
                            f"ORD{yr}{random.randint(10000, 99999)}",
                            rand_date_in_quarter(yr, q_label),
                            random.choice(CLAIM_TYPES),
                            amt,
                            random.choices(st_cl, weights=[20, 30, 15, 35])[0],
                            round(random.uniform(*BizParams.CLAIM_PROCESS_DAYS), 1),
                            qk,
                        ),
                    )
                    count_cl += 1
                    total += 1
            print(f"  [OK] cs_claim: {count_cl} 条")
        else:
            print("  [SKIP] cs_claim 已有数据")

    conn.commit()
    return total


# ============================================================
# 销售域数据生成
# ============================================================

def generate_sales_data(conn) -> int:
    total = 0
    with conn.cursor() as cur:
        # --- 订单 ---
        count_ord = 0
        if row_count(cur, "sales_order") == 0:
            statuses = ["已完成", "已取消", "退款中", "已支付", "发货中"]

            for q_label, months in QUARTERS:
                yr = months[0][1]
                qk = make_quarter_key(yr, q_label)
                _, ord_factor = get_season_factor(yr, q_label)
                n = int(RECORDS["sales_order"] / 9 * ord_factor)
                n = max(n, 15)

                for _ in range(n):
                    amt = round(random.uniform(*BizParams.ORDER_AMOUNT), 2)
                    qty = random.randint(*BizParams.QTY_RANGE)
                    unit_p = round(amt / max(qty, 1), 2)
                    cur.execute(
                        "INSERT INTO sales_order "
                        "(order_no, order_date, customer_id, product_category, product_name, quantity, unit_price, total_amount, channel, status, quarter) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        (
                            f"ORD{yr}{random.randint(10000, 99999)}",
                            rand_date_in_quarter(yr, q_label),
                            f"CUST{random.randint(1000, 5800)}",
                            random.choices(CAT_NAMES, weights=CAT_WEIGHTS)[0],
                            None,  # product_name 可为空
                            qty, unit_p, amt,
                            random.choices(CHANNEL_NAMES, weights=CHANNEL_WEIGHTS)[0],
                            random.choices(statuses, weights=[72, 8, 6, 10, 4])[0],
                            qk,
                        ),
                    )
                    count_ord += 1
                    total += 1
            print(f"  [OK] sales_order: {count_ord} 条")
        else:
            print("  [SKIP] sales_order 已有数据")

        # --- 每日 GMV（采样部分天） ---
        count_gmv = 0
        if row_count(cur, "sales_daily_gmv") == 0:
            for q_label, months in QUARTERS:
                yr = months[0][1]
                qk = make_quarter_key(yr, q_label)
                gmv_factor, ord_factor = get_season_factor(yr, q_label)

                for m_str, m_yr, m_num in months:
                    # 每月采样 ~7 天（不是每天，避免数据过多）
                    days_in_month = 28 if m_num == 2 else (30 if m_num in (4,6,9,11) else 31)
                    sample_days = sorted(random.sample(range(1, days_in_month + 1), min(7, days_in_month)))

                    for d in sample_days:
                        base_gmv = BizParams.DAILY_GMV_BASE * gmv_factor
                        # 加入随机波动 ±20%
                        gmv = round(base_gmv * random.uniform(0.80, 1.20), 2)

                        base_orders = int(BizParams.DAILY_ORDERS_BASE * ord_factor)
                        oc = int(base_orders * random.uniform(0.75, 1.30))

                        aov = round(gmv / max(oc, 1), 2)
                        cr = round(random.uniform(*BizParams.CONVERSION_RATE), 4)
                        new_u = int(oc * random.uniform(0.15, 0.40))
                        ret_u = oc - new_u

                        cur.execute(
                            "INSERT INTO sales_daily_gmv "
                            "(stat_date, gmv, order_count, avg_order_value, conversion_rate, new_user_count, returning_user_count, quarter) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                            (f"{m_yr}-{m_str}-{d:02d}", gmv, oc, aov, cr, new_u, ret_u, qk),
                        )
                        count_gmv += 1
                        total += 1
            print(f"  [OK] sales_daily_gmv: {count_gmv} 条")
        else:
            print("  [SKIP] sales_daily_gmv 已有数据")

    conn.commit()
    return total


# ============================================================
# 财务域数据生成
# ============================================================

def generate_finance_data(conn) -> int:
    total = 0
    with conn.cursor() as cur:

        # --- 营收 ---
        count_rev = 0
        if row_count(cur, "finance_revenue") == 0:
            running_rev = 0  # 用于计算 YoY
            prev_year_same_month_rev = None

            for q_idx, (q_label, months) in enumerate(QUARTERS):
                for m_str, m_yr, m_num in months:
                    qk = make_quarter_key(m_yr, q_label)
                    gmv_f, _ = get_season_factor(m_yr, q_label)

                    base_rev = BizParams.MONTHLY_REVENUE_BASE * gmv_f
                    # 缓慢增长趋势（每年约 +8%~15%）
                    year_growth = 1.0 + (m_yr - 2024) * random.uniform(0.08, 0.15)
                    # 月内随机波动
                    rev = round(base_rev * year_growth * random.uniform(0.92, 1.08), 2)

                    # YoY 计算
                    if prev_year_same_month_rev is not None:
                        yoy = round((rev - prev_year_same_month_rev) / max(prev_year_same_month_rev, 1), 4)
                    else:
                        yoy = round(random.uniform(-0.02, 0.12), 4)

                    prod_sales = round(rev * random.uniform(0.82, 0.90), 2)
                    svc_rev = round(rev * random.uniform(0.06, 0.12), 2)
                    other_rev = rev - prod_sales - svc_rev

                    cur.execute(
                        "INSERT INTO finance_revenue "
                        "(month, total_revenue, product_sales, service_revenue, other_revenue, yoy_growth, quarter) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                        (f"{m_yr}-{m_str}", rev, prod_sales, round(svc_rev, 2), round(other_rev, 2), yoy, qk),
                    )

                    # 记录用于下一年同月 YoY 对比
                    if m_str == "03" and q_label == "Q1":
                        prev_year_same_month_rev = rev

                    count_rev += 1
                    total += 1
            print(f"  [OK] finance_revenue: {count_rev} 条")
        else:
            print("  [SKIP] finance_revenue 已有数据")

        # --- 成本 ---
        count_cost = 0
        if row_count(cur, "finance_cost") == 0:
            for q_idx, (q_label, months) in enumerate(QUARTERS):
                for m_str, m_yr, m_num in months:
                    qk = make_quarter_key(m_yr, q_label)
                    gmv_f, _ = get_season_factor(m_yr, q_label)

                    base_cost = BizParams.MONTHLY_REVENUE_BASE * gmv_f * random.uniform(0.72, 0.88)
                    year_adj = 1.0 + (m_yr - 2024) * random.uniform(0.06, 0.12)
                    total_c = round(base_cost * year_adj * random.uniform(0.95, 1.05), 2)

                    cogs = round(total_c * random.uniform(*BizParams.COGS_RATIO), 2)
                    mkt = round(total_c * random.uniform(*BizParams.MKT_RATIO), 2)
                    hr = round(total_c * random.uniform(*BizParams.HR_RATIO), 2)
                    ops = round(total_c * random.uniform(0.06, 0.12), 2)
                    other_c = total_c - cogs - mkt - hr - ops

                    cur.execute(
                        "INSERT INTO finance_cost "
                        "(month, total_cost, cogs, marketing_cost, personnel_cost, operations_cost, other_cost, quarter) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                        (f"{m_yr}-{m_str}", total_c, cogs, mkt, hr, ops, round(other_c, 2), qk),
                    )
                    count_cost += 1
                    total += 1
            print(f"  [OK] finance_cost: {count_cost} 条")
        else:
            print("  [SKIP] finance_cost 已有数据")

        # --- 利润 ---
        count_pf = 0
        if row_count(cur, "finance_profit") == 0:
            for q_idx, (q_label, months) in enumerate(QUARTERS):
                for m_str, m_yr, m_num in months:
                    qk = make_quarter_key(m_yr, q_label)
                    gmv_f, _ = get_season_factor(m_yr, q_label)

                    base_rev = BizParams.MONTHLY_REVENUE_BASE * gmv_f
                    year_adj = 1.0 + (m_yr - 2024) * random.uniform(0.08, 0.15)
                    rev = round(base_rev * year_adj * random.uniform(0.92, 1.08), 2)

                    # 成本率随年份微降（效率提升）
                    cost_ratio = random.uniform(0.72, 0.85) - (m_yr - 2024) * 0.015
                    cost_ratio = max(0.65, cost_ratio)
                    cost_val = round(rev * cost_ratio, 2)

                    gp = round(rev - cost_val, 2)
                    # 净利润率在合理范围内
                    net_margin = random.uniform(*BizParams.MARGIN_RATE)
                    np_ = round(gp * random.uniform(0.70, 0.95), 2)
                    margin_pct = round(np_ / max(rev, 1), 4)

                    cur.execute(
                        "INSERT INTO finance_profit "
                        "(month, revenue, cost, gross_profit, net_profit, profit_margin, quarter) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                        (f"{m_yr}-{m_str}", rev, cost_val, gp, np_, margin_pct, qk),
                    )
                    count_pf += 1
                    total += 1
            print(f"  [OK] finance_profit: {count_pf} 条")
        else:
            print("  [SKIP] finance_profit 已有数据")

    conn.commit()
    return total


# ============================================================
# DDL 辅助
# ============================================================

def _execute_ddl(cursor, ddl_sql: str):
    for stmt in ddl_sql.split(";"):
        s = stmt.strip()
        if s:
            cursor.execute(s)


# ============================================================
# 主函数
# ============================================================

def main():
    print("=" * 60)
    print(" Decision-Dashboard 数据重建脚本")
    print(" 模式：小型企业 | 时间范围：2024-Q1 ~ 2026-Q1")
    print("=" * 60)

    grand_total = 0

    # ---- Step 0: 删除并重建三个数据库 ----
    print("\n[0] 删除旧数据库并重新创建 ...")
    try:
        with get_root_conn() as root_conn:
            with root_conn.cursor() as cur:
                for domain, db_name in DATABASES.items():
                    cur.execute(f"DROP DATABASE IF EXISTS `{db_name}`")
                    cur.execute(
                        f"CREATE DATABASE `{db_name}` "
                        f"DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                    )
                    print(f"  [OK] `{db_name}` 已重建 ({domain})")
    except Exception as e:
        print(f"  [ERROR] 数据库操作失败: {e}")
        print(f"  请确认 MySQL 服务已启动且连接参数正确。")
        return

    # ---- Step 1: 客服域 ----
    try:
        print("\n[1/3] 初始化客服域 (db_cs) ...")
        conn = get_conn("cs")
        with conn.cursor() as cur:
            _execute_ddl(cur, CS_DDL)
        grand_total += generate_cs_data(conn)
        conn.close()
    except Exception as e:
        print(f"  [FATAL] 客服域失败: {e}")
        import traceback; traceback.print_exc()
        return

    # ---- Step 2: 销售域 ----
    try:
        print("\n[2/3] 初始化销售域 (db_sales) ...")
        conn = get_conn("sales")
        with conn.cursor() as cur:
            _execute_ddl(cur, SALES_DDL)
        grand_total += generate_sales_data(conn)
        conn.close()
    except Exception as e:
        print(f"  [FATAL] 销售域失败: {e}")
        import traceback; traceback.print_exc()
        return

    # ---- Step 3: 财务域 ----
    try:
        print("\n[3/3] 初始化财务域 (db_finance) ...")
        conn = get_conn("finance")
        with conn.cursor() as cur:
            _execute_ddl(cur, FINANCE_DDL)
        grand_total += generate_finance_data(conn)
        conn.close()
    except Exception as e:
        print(f"  [FATAL] 财务域失败: {e}")
        import traceback; traceback.print_exc()
        return

    print(f"\n{'=' * 60}")
    print(f" 数据重建完成！共写入 {grand_total} 条测试数据")
    print(f" 时间范围：2024-Q1 ~ 2026-Q1（共 9 个季度）")
    print(f" 企业规模：小型（年营收约 2500~4000 万）")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    main()
