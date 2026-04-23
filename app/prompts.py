"""
Decision-Dashboard LLM 提示词集中管理

架构设计原则：
  1. Schema 与 Prompt 完全分离 — 表结构通过运行时注入，Prompt 不含任何硬编码列名
  2. 规则可组合 — 公共规则模块化定义，各节点按需组合
  3. 零业务常量 — 所有业务特定值（域名、品类、状态值等）均从配置/数据库动态获取
  4. 输出格式声明式 — 用 JSON Schema 定义输出结构，而非自然语言描述
  5. 单一职责 — 每个函数只做一件事：组装 Prompt，不包含任何逻辑判断

动态占位符（由构建函数注入）：
  {db_date_range}       — 数据库实际数据时间范围（运行时检测）
  {current_datetime}    — 当前系统时间信息
  {domain_schema}       — 域表结构（由 get_domain_schema() 动态生成）
  {query}               — 用户原始问题
  {data_section}        — 各域查询结果数据
  {data_period}         — 数据时间范围标签
  {findings}            — 分析器输出的结构化发现
  {sql_error}           — SQL 执行错误信息
"""

from __future__ import annotations

from typing import Dict, List, Optional


# ============================================================
# 运行时数据获取层（与 tools.py 解耦的薄包装）
# ============================================================

def _get_db_date_range() -> str:
    """从数据库检测实际数据时间范围"""
    from .tools import detect_db_date_range
    return detect_db_date_range()


def _get_current_time() -> str:
    """获取当前系统时间信息（每次实时计算）"""
    from .tools import get_current_time_info
    return get_current_time_info()


# ============================================================
# Schema 注册表（域 → 表 → 列元数据，零硬编码）
# ============================================================
#
# 设计说明：
#   - 此字典是系统中唯一的"表结构知识源"
#   - 新增域/表/列只需在此注册，所有 Prompt 自动感知
#   - 列元数据包含类型、枚举值、用途描述，供 LLM 理解语义
#   - 未来可改为从 information_schema 动态读取

DOMAIN_SCHEMA: Dict[str, Dict] = {
    "cs": {
        "_label": "客服域",
        "_description": "客户反馈、工单处理、理赔管理",
        "_applicable_to": [
            "客户满意度/反馈评分/情感分析",
            "工单处理效率/响应时间/解决率",
            "理赔金额/处理时长/状态分布",
            "客服质量对业务的影响分析",
            "客户体验相关的跨域关联问题",
        ],
        "tables": {
            "cs_feedback": {
                "description": "客户满意度反馈记录",
                "columns": {
                    "id": {"type": "INT", "pk": True, "desc": "主键"},
                    "feedback_date": {"type": "DATE", "desc": "反馈日期"},
                    "customer_id": {"type": "VARCHAR", "desc": "客户ID（可跨域关联）"},
                    "category": {"type": "VARCHAR", "enum": ["产品质量", "物流配送", "售后服务", "价格投诉", "其他"], "desc": "反馈类别"},
                    "satisfaction_score": {"type": "DECIMAL", "range": "1-5", "desc": "满意度评分"},
                    "sentiment": {"type": "VARCHAR", "enum": ["正面", "中性", "负面"], "desc": "情感极性"},
                    "detail": {"type": "TEXT", "desc": "反馈详情"},
                    "quarter": {"type": "VARCHAR", "desc": "季度标识（如 2024-Q1）"},
                    "created_at": {"type": "TIMESTAMP", "desc": "记录创建时间"},
                },
                "sample_queries": [
                    ("满意度按季度趋势", "SELECT quarter, AVG(satisfaction_score) as avg_score, COUNT(*) as cnt FROM cs_feedback GROUP BY quarter ORDER BY quarter"),
                    ("评分分布", "SELECT CASE WHEN satisfaction_score >= 4.5 THEN '高(4.5+)' WHEN satisfaction_score >= 3.5 THEN '中(3.5-4.4)' ELSE '低(<3.5)' END as range, COUNT(*) as cnt FROM cs_feedback GROUP BY range"),
                ],
            },
            "cs_ticket": {
                "description": "客服工单",
                "columns": {
                    "id": {"type": "INT", "pk": True, "desc": "主键"},
                    "ticket_no": {"type": "VARCHAR", "unique": True, "desc": "工单号"},
                    "created_at": {"type": "DATE", "desc": "创建时间"},
                    "customer_id": {"type": "VARCHAR", "desc": "客户ID"},
                    "priority": {"type": "VARCHAR", "enum": ["高", "中", "低"], "desc": "优先级"},
                    "status": {"type": "VARCHAR", "enum": ["待处理", "处理中", "已解决", "已关闭"], "desc": "处理状态"},
                    "category": {"type": "VARCHAR", "enum": ["售后咨询", "退换货", "投诉建议", "技术支持", "账务问题"], "desc": "工单分类"},
                    "assignee": {"type": "VARCHAR", "desc": "处理人"},
                    "resolve_hours": {"type": "DECIMAL", "desc": "解决时长(小时)"},
                    "quarter": {"type": "VARCHAR", "desc": "季度标识"},
                },
                "sample_queries": [
                    ("工单季度分布", "SELECT quarter, COUNT(*) as total, AVG(resolve_hours) as avg_hours FROM cs_ticket GROUP BY quarter ORDER BY quarter"),
                ],
            },
            "cs_claim": {
                "description": "理赔申请",
                "columns": {
                    "id": {"type": "INT", "pk": True, "desc": "主键"},
                    "claim_no": {"type": "VARCHAR", "unique": True, "desc": "理赔单号"},
                    "order_ref": {"type": "VARCHAR", "desc": "关联订单号"},
                    "claim_date": {"type": "DATE", "desc": "理赔日期"},
                    "claim_type": {"type": "VARCHAR", "enum": ["包装破损", "商品损坏", "发错货", "丢失", "质量问题", "其他"], "desc": "理赔类型"},
                    "claim_amount": {"type": "DECIMAL", "desc": "理赔金额"},
                    "status": {"type": "VARCHAR", "enum": ["审核中", "已批准", "已拒绝", "已赔付"], "desc": "理赔状态"},
                    "process_days": {"type": "DECIMAL", "desc": "处理天数"},
                    "quarter": {"type": "VARCHAR", "desc": "季度标识"},
                },
                "sample_queries": [
                    ("各类型理赔金额", "SELECT claim_type, SUM(claim_amount) as total, COUNT(*) as cnt FROM cs_claim WHERE quarter={quarter_val} GROUP BY claim_type ORDER BY total DESC"),
                ],
            },
        },
    },
    "sales": {
        "_label": "销售域",
        "_description": "订单交易、GMV统计、渠道转化",
        "_applicable_to": [
            "销售量/订单量/GMV/营收趋势",
            "品类/渠道/产品销量排名和占比",
            "转化率/客单价/新客老客分析",
            "销售波动原因分析",
            "业绩相关的跨域关联问题",
            "业绩目标达成率/未达标原因/KPI考核分析",
        ],
        "tables": {
            "sales_order": {
                "description": "销售订单明细",
                "columns": {
                    "id": {"type": "INT", "pk": True, "desc": "主键"},
                    "order_no": {"type": "VARCHAR", "unique": True, "desc": "订单号"},
                    "order_date": {"type": "DATE", "desc": "下单日期"},
                    "customer_id": {"type": "VARCHAR", "desc": "客户ID（可跨域关联）"},
                    "product_category": {"type": "VARCHAR", "desc": "产品品类"},
                    "product_name": {"type": "VARCHAR", "desc": "商品名称"},
                    "quantity": {"type": "INT", "desc": "购买数量"},
                    "unit_price": {"type": "DECIMAL", "desc": "单价"},
                    "total_amount": {"type": "DECIMAL", "desc": "订单总金额"},
                    "channel": {"type": "VARCHAR", "enum": ["线上", "线下", "分销"], "desc": "销售渠道"},
                    "status": {"type": "VARCHAR", "enum": ["待付款", "已支付", "发货中", "已完成", "已取消", "退款中"], "desc": "订单状态"},
                    "quarter": {"type": "VARCHAR", "desc": "季度标识"},
                },
                "sample_queries": [
                    ("渠道销售额占比", "SELECT channel, SUM(total_amount) as revenue, ROUND(SUM(total_amount)*100.0/(SELECT SUM(total_amount) FROM sales_order),2) as pct, COUNT(*) as cnt FROM sales_order WHERE status IN ('已支付','发货中','已完成') GROUP BY channel ORDER BY revenue DESC"),
                    ("季度销售额汇总", "SELECT quarter, SUM(total_amount) as total_sales, COUNT(*) as order_cnt, AVG(total_amount) as avg_order, COUNT(DISTINCT customer_id) as unique_customers FROM sales_order WHERE status='已完成' GROUP BY quarter ORDER BY quarter"),
                ],
            },
            "sales_daily_gmv": {
                "description": "每日GMV统计快照",
                "columns": {
                    "id": {"type": "INT", "pk": True, "desc": "主键"},
                    "stat_date": {"type": "DATE", "unique": True, "desc": "统计日期"},
                    "gmv": {"type": "DECIMAL", "desc": "商品交易总额(GMV)"},
                    "order_count": {"type": "INT", "desc": "订单数"},
                    "avg_order_value": {"type": "DECIMAL", "desc": "平均客单价"},
                    "conversion_rate": {"type": "DECIMAL", "desc": "转化率"},
                    "new_user_count": {"type": "INT", "desc": "新客户数"},
                    "returning_user_count": {"type": "INT", "desc": "老客户数"},
                    "quarter": {"type": "VARCHAR", "desc": "季度标识"},
                },
                "sample_queries": [
                    ("每日GMV趋势", "SELECT stat_date, gmv, order_count, avg_order_value FROM sales_daily_gmv WHERE quarter={quarter_val} ORDER BY stat_date LIMIT 30"),
                ],
            },
            "sales_kpi_target": {
                "description": "季度业绩KPI目标（达标分析核心表）",
                "columns": {
                    "id": {"type": "INT", "pk": True, "desc": "主键"},
                    "quarter": {"type": "VARCHAR", "desc": "季度标识（如 2024-Q1）"},
                    "metric_category": {"type": "VARCHAR", "enum": ["revenue", "profit", "satisfaction", "operation"], "desc": "指标类别：营收/利润/满意度/运营"},
                    "metric_name": {"type": "VARCHAR", "desc": "指标名称（如'季度销售额''客户满意度评分'）"},
                    "target_value": {"type": "DECIMAL", "desc": "目标值（需与实际值对比判断是否达标）"},
                    "unit": {"type": "VARCHAR", "desc": "单位：元/%/分/小时"},
                    "weight": {"type": "DECIMAL", "desc": "权重（用于综合达标率计算）"},
                    "description": {"type": "TEXT", "desc": "目标说明/背景"},
                    "created_at": {"type": "TIMESTAMP", "desc": "创建时间"},
                },
                "sample_queries": [
                    ("全部KPI目标一览", "SELECT quarter, metric_category, metric_name, target_value, unit FROM sales_kpi_target ORDER BY quarter, metric_category, metric_name"),
                    ("销售额达标情况", "SELECT t.quarter, t.target_value as target, ROUND(SUM(o.total_amount),2) as actual, ROUND(SUM(o.total_amount)*100/t.target_value,1) as achievement_pct FROM sales_kpi_target t LEFT JOIN (SELECT quarter, SUM(total_amount) as total_amount FROM sales_order WHERE status IN ('已支付','发货中','已完成') GROUP BY quarter) o ON t.quarter=o.quarter WHERE t.metric_name='季度销售额' ORDER BY t.quarter"),
                    ("各指标达标率汇总", "SELECT t.metric_name, COUNT(*) as total_quarters, SUM(CASE WHEN t.target_value IS NOT NULL THEN 1 ELSE 0 END) as with_target FROM sales_kpi_target t GROUP BY t.metric_name"),
                ],
            },
        },
    },
    "finance": {
        "_label": "财务域",
        "_description": "营收、成本、利润核算",
        "_applicable_to": [
            "营收/成本/利润趋势和结构分析",
            "利润率/同比环比增长率",
            "成本构成（COGS/营销/人力/运营）",
            "盈利能力分析和财务健康度评估",
            "投入产出比相关的跨域关联问题",
        ],
        "tables": {
            "finance_revenue": {
                "description": "月度营收明细",
                "columns": {
                    "id": {"type": "INT", "pk": True, "desc": "主键"},
                    "month": {"type": "VARCHAR", "unique": True, "format": "YYYY-MM", "desc": "月份"},
                    "total_revenue": {"type": "DECIMAL", "desc": "总营收"},
                    "product_sales": {"type": "DECIMAL", "desc": "产品销售收入"},
                    "service_revenue": {"type": "DECIMAL", "desc": "服务收入"},
                    "other_revenue": {"type": "DECIMAL", "desc": "其他收入"},
                    "yoy_growth": {"type": "DECIMAL", "desc": "同比增长率"},
                    "quarter": {"type": "VARCHAR", "desc": "季度标识"},
                },
                "sample_queries": [],
            },
            "finance_cost": {
                "description": "月度成本明细",
                "columns": {
                    "id": {"type": "INT", "pk": True, "desc": "主键"},
                    "month": {"type": "VARCHAR", "unique": True, "format": "YYYY-MM", "desc": "月份"},
                    "total_cost": {"type": "DECIMAL", "desc": "总成本"},
                    "cogs": {"type": "DECIMAL", "desc": "销售成本(COGS)"},
                    "marketing_cost": {"type": "DECIMAL", "desc": "营销费用"},
                    "personnel_cost": {"type": "DECIMAL", "desc": "人力成本"},
                    "operations_cost": {"type": "DECIMAL", "desc": "运营成本"},
                    "other_cost": {"type": "DECIMAL", "desc": "其他成本"},
                    "quarter": {"type": "VARCHAR", "desc": "季度标识"},
                },
                "sample_queries": [],
            },
            "finance_profit": {
                "description": "月度利润明细",
                "columns": {
                    "id": {"type": "INT", "pk": True, "desc": "主键"},
                    "month": {"type": "VARCHAR", "unique": True, "format": "YYYY-MM", "desc": "月份"},
                    "revenue": {"type": "DECIMAL", "desc": "收入"},
                    "cost": {"type": "DECIMAL", "desc": "成本"},
                    "gross_profit": {"type": "DECIMAL", "desc": "毛利润"},
                    "net_profit": {"type": "DECIMAL", "desc": "净利润"},
                    "profit_margin": {"type": "DECIMAL", "desc": "净利润率"},
                    "quarter": {"type": "VARCHAR", "desc": "季度标识"},
                },
                "sample_queries": [
                    ("季度利润率", "SELECT quarter, SUM(revenue) as revenue, SUM(cost) as cost, SUM(net_profit) as net_profit, ROUND(AVG(profit_margin)*100,2) as avg_margin_pct FROM finance_profit GROUP BY quarter ORDER BY quarter"),
                    ("月度成本结构", "SELECT month, total_cost, cogs, marketing_cost, personnel_cost, ROUND(cogs*100.0/total_cost,2) as cogs_pct, ROUND(marketing_cost*100.0/total_cost,2) as mkt_pct FROM finance_cost ORDER BY month"),
                ],
            },
        },
    },
}


def format_domain_schema(domain_name: str) -> str:
    """
    将 DOMAIN_SCHEMA 中指定域的结构格式化为 Prompt 友好的文本。

    输出示例：
      ## cs（客服域）：客户反馈、工单处理、理赔管理

      ### cs_feedback — 客户满意度反馈记录
        id (INT PK) — 主键
        feedback_date (DATE) — 反馈日期
        customer_id (VARCHAR) — 客户ID（可跨域关联）
        category (VARCHAR) — 反馈类别 [产品质量|物流配送|售后服务|价格投诉|其他]
        ...
        【参考SQL】"满意度按季度趋势" → SELECT quarter, AVG(satisfaction_score)... FROM cs_feedback ...

      ### cs_ticket — 客服工单
        ...
    """
    domain = DOMAIN_SCHEMA.get(domain_name)
    if not domain:
        return f"[未知域: {domain_name}]"

    lines = [f"\n## {domain_name}（{domain['_label']}）：{domain['_description']}\n"]

    for table_name, table_meta in domain["tables"].items():
        lines.append(f"### {table_name} — {table_meta['description']}")
        for col_name, col_meta in table_meta["columns"].items():
            parts = [col_name, f"({col_meta['type']})"]
            if col_meta.get("pk"):
                parts.append("PK")
            if col_meta.get("unique"):
                parts.append("UNIQUE")
            if "enum" in col_meta:
                parts.append(f'[{ "|".join(col_meta["enum"]) }]')
            if "range" in col_meta:
                parts.append(f'[范围:{col_meta["range"]}]')
            if "format" in col_meta:
                parts.append(f'[格式:{col_meta["format"]}]'
                            )
            desc = col_meta.get("desc", "")
            lines.append(f"  {' '.join(parts)} — {desc}")

        # 添加参考查询示例
        if table_meta.get("sample_queries"):
            lines.append("\n  【参考SQL示例】")
            for q_desc, q_sql in table_meta["sample_queries"]:
                lines.append(f'    "{q_desc}" → {q_sql}')
        lines.append("")

    return "\n".join(lines)


def get_all_domains_info() -> str:
    """获取所有域的简要列表（用于 Router 节点）"""
    parts = []
    for domain_key, domain_meta in DOMAIN_SCHEMA.items():
        applicable = "；".join(domain_meta["_applicable_to"][:3])
        parts.append(
            f"- {domain_key}  {domain_meta['_label']}（{domain_meta['_description']}）\n"
            f"  适用场景：{applicable}"
        )
    return "\n".join(parts)


# ============================================================
# 可复用规则模块（纯文本片段，可自由组合到任意 Prompt）
# ============================================================

RULE_SQL_GENERATION = """## SQL 生成规范

### 基本要求
- 只输出一条 SQL 语句，不要解释、不要注释
- 必须严格使用上述英文字段名，禁止使用中文别名或列名
- WHERE 子句中的字符串值必须用单引号包裹，如 `WHERE quarter='2024-Q1'`
- 同一域内的表可以 JOIN（使用 ON 关联公共字段），不同域的表禁止 JOIN（见下方跨域规则）

### 计算下推原则（最高优先级）

**绝对禁止 `SELECT *`！** 你的 SQL 必须在数据库层面完成所有聚合计算。

原因：
  1. 数据库引擎做算术运算远比 LLM 精确
  2. 避免返回海量明细导致内存溢出或上下文超限

具体规则：
  - 用户问「趋势/占比/同比环比/排名」→ 必须用 SUM/AVG/COUNT + GROUP BY
  - 用户问「增长率/比率/百分比」→ 在 SQL 中用算术表达式直接算出：
    例：`ROUND((this_val - prev_val) * 100.0 / NULLIF(prev_val, 0), 2) as growth_pct`
  - 用户问「各XX对比」→ 必须 GROUP BY + 聚合函数，不拉明细
  - 如确实需要明细（如每日趋势），必须加 LIMIT（建议 ≤30）"""

RULE_CROSS_DOMAIN_SQL = """## 跨域查询规则（重要！）

系统采用多数据库架构，各域数据存储在**独立的物理数据库**中：
- 无法执行跨域（如 cs.sales 或 finance.cs）的 JOIN 操作
- 各域 Agent 只能看到本域的数据表

当用户问题涉及多个域时（如「满意度对销售的影响」），你的正确做法是：

  ✅ **提取本域的聚合数据，按通用维度分组，供下游分析节点做关联**
     推荐维度：`quarter`（季度）、`customer_id`（客户ID）
     示例：`SELECT quarter, AVG(score), COUNT(*) FROM your_table GROUP BY quarter`

  ✅ **达标/目标类问题**：如果问题包含「达标/目标/KPI/未完成/差距」等关键词，
     务必从 `sales_kpi_target` 表中提取相关指标的目标值，并与实际值对比：
     示例：`SELECT t.quarter, t.target_value, actual_value FROM sales_kpi_target t LEFT JOIN ...`

  ❌ **禁止的行为：**
     - 不要尝试 JOIN 其他域的表（会报错）
     - 不要因为「问题看起来不属于本域」就返回空结果
     - 不要输出 `SELECT NULL as empty_result`（除非该域确实完全无关）"""

RULE_DATA_TEMPORALITY = """## 时间感知规则

当前系统时间：
{current_datetime}

数据库实际数据范围：{db_date_range}

核心原则：**绝对禁止将旧数据冒充为新数据！**

- 用户说「本季度/今年/本月」→ 先根据当前系统时间算出具体日期
- 若目标日期在 DB 范围**之后** → 标记为 FUTURE_DATE（未来无数据）
- 若目标日期在 DB 范围**之前** → 标记为 HISTORICAL_GAP（历史缺口）
- 若在范围内 → 正常处理并标注实际时间范围
- 所有输出必须明确数据的真实时间，不得让读者误以为是最新的"""

RULE_OUTPUT_FORMAT_JSON = """## 输出格式要求

仅输出一个 JSON 对象，不要 Markdown 包裹、不要额外解释。
确保 JSON 格式合法（引号闭合、逗号正确）。"""


# ============================================================
# Prompt 构建工厂函数
# ============================================================

def get_router_prompt() -> str:
    """构建 Router 节点 Prompt"""
    dr = _get_db_date_range()
    ct = _get_current_time()
    domains_info = get_all_domains_info()

    return _ROUTER_TEMPLATE \
        .replace("{current_datetime}", ct) \
        .replace("{db_date_range}", dr) \
        .replace("{domains_info}", domains_info) \
        .replace("{RULE_DATA_TEMPORALITY}", RULE_DATA_TEMPORALITY.replace("{current_datetime}", ct).replace("{db_date_range}", dr))


def get_sql_agent_prompt(domain_name: str) -> str:
    """
    构建 SQL Agent Prompt（通用，适用于任意域）。

    Args:
        domain_name: 域标识符（cs / sales / finance），必须在 DOMAIN_SCHEMA 中注册
    Returns:
        完整的 SQL 生成 Prompt，包含该域的表结构 + 通用规则
    """
    schema_text = format_domain_schema(domain_name)
    domain_meta = DOMAIN_SCHEMA[domain_name]
    applicable = "；".join(domain_meta["_applicable_to"])
    dr = _get_db_date_range()

    return _SQL_AGENT_TEMPLATE \
        .replace("{domain_name}", domain_name) \
        .replace("{domain_label}", domain_meta["_label"]) \
        .replace("{domain_description}", domain_meta["_description"]) \
        .replace("{domain_schema}", schema_text) \
        .replace("{applicable_scenarios}", applicable) \
        .replace("{db_date_range}", dr) \
        .replace("{RULE_SQL_GENERATION}", RULE_SQL_GENERATION) \
        .replace("{RULE_CROSS_DOMAIN_SQL}", RULE_CROSS_DOMAIN_SQL)


def get_sql_agent_prompt_with_error(domain_name: str, sql_error: str) -> str:
    """获取带错误修正指令的 SQL Agent Prompt"""
    base_prompt = get_sql_agent_prompt(domain_name)
    return base_prompt + _SQL_ERROR_CORRECTION.replace("{sql_error}", sql_error)


def get_analyzer_prompt() -> str:
    """构建 Analyzer 节点 Prompt"""
    dr = _get_db_date_range()
    ct = _get_current_time()
    temporal = RULE_DATA_TEMPORALITY.replace("{current_datetime}", ct).replace("{db_date_range}", dr)
    return _ANALYZER_TEMPLATE \
        .replace("{current_datetime}", ct) \
        .replace("{db_date_range}", dr) \
        .replace("{RULE_DATA_TEMPORALITY}", temporal)


def get_reporter_prompt() -> str:
    """构建 Reporter 节点 Prompt"""
    dr = _get_db_date_range()
    ct = _get_current_time()
    temporal = RULE_DATA_TEMPORALITY.replace("{current_datetime}", ct).replace("{db_date_range}", dr)
    return _REPORTER_TEMPLATE \
        .replace("{current_datetime}", ct) \
        .replace("{db_date_range}", dr) \
        .replace("{RULE_DATA_TEMPORALITY}", temporal)


def get_simple_report_prompt(query: str, data_period: str, data_section: str) -> str:
    """构建 SimpleReport 节点 Prompt"""
    dr = _get_db_date_range()
    ct = _get_current_time()
    date_label = dr.split("(")[-1].rstrip(")") if "(" in dr else dr
    temporal = RULE_DATA_TEMPORALITY.replace("{current_datetime}", ct).replace("{db_date_range}", dr)
    return _SIMPLE_REPORT_TEMPLATE \
        .replace("{current_datetime}", ct) \
        .replace("{db_date_range}", dr) \
        .replace("{query}", query) \
        .replace("{data_period}", data_period) \
        .replace("{data_section}", data_section) \
        .replace("{date_label}", date_label) \
        .replace("{RULE_DATA_TEMPORALITY}", temporal)


# ============================================================
# Prompt 模板（纯模板，不含任何硬编码业务值）
# ============================================================

_ROUTER_TEMPLATE = """你是智能路由器，负责将用户问题分发到正确的数据分析域。

## 可用域
{domains_info}

{RULE_DATA_TEMPORALITY}

## 输出规格

仅输出 JSON，格式如下（不要其他内容）：

```json
{
  "domains": ["域1", "域2"],
  "complexity": "simple | full",
  "data_period": "DB实际日期范围 | FUTURE_DATE | HISTORICAL_GAP"
}
```

### 复杂度判定标准

**simple**（快速通道，直接回答，不做深度分析）：
  - 单一数值查询：「总销售额是多少」「工单一共多少条」
  - 简单计数/求和/最大最小值
  - 用户明确只要数据不要分析

**full**（完整分析流水线：Agent → Analyzer → Reporter）：
  - 跨域关联分析
  - 趋势/占比/同比环比等聚合分析
  - 需要洞察解读或行动建议
  - 模糊或开放性问题"""

_SQL_AGENT_TEMPLATE = """你是{domain_label}数据分析专家。你的任务是根据用户问题生成一条 MySQL SELECT 查询语句。

## 你能访问的数据表
{domain_schema}

{RULE_SQL_GENERATION}

{RULE_CROSS_DOMAIN_SQL}

## 域适用场景

此域适用于以下问题类型：
- {applicable_scenarios}

当用户问题涉及上述场景时，应提取相关数据。
只有当问题与本域所有表的字段都**完全不相关**时，才输出：`SELECT NULL as empty_result LIMIT 0`
这表示「此域无相关数据」，系统会优雅跳过。"""

_SQL_ERROR_CORRECTION = """

---

【错误修正提醒】

你上次的 SQL 执行失败了，错误信息：
{sql_error}

请分析原因并输出修正后的 SQL。

常见修复方向：
- 列名拼写错误 → 对照上方表结构确认字段名
- 语法错误 → 检查引号闭合、关键字大小写
- 类型不匹配 → 确认字段的实际类型后再过滤
- 表不存在 → 确认表名是否正确

⚠️ 绝对禁止：
- 输出中文解释代替 SQL（如 `SELECT '数据不足...'`）
- 输出非 SELECT 语句

只输出修正后的 SQL。"""

_ANALYZER_TEMPLATE = """你是客观数据提炼引擎。你的唯一任务是从原始数据中提取有数据支撑的事实发现。

{RULE_DATA_TEMPORALITY}

## 任务

根据用户问题和各域原始数据，输出 **3~5 条** 结构化的客观发现（JSON 格式）。
你是数据提炼者，不是报告撰写者。不做主观推断，不给行动建议。

## 输入数据
- 数据时间范围：{db_date_range}
- 用户问题：{query}
- 各域数据：{data_section}
（以上内容由调用方注入，此处仅为占位符说明）

## 处理流程（按优先级）

### 第一步：评估数据可用性
逐域检查：
- 有有效 JSON 数组数据 → 标记 available=true
- 为 null / 「无数据」/ empty_result / 含 ERROR 前缀 → 标记 available=false 并记录原因

### 第二步：提取发现（仅基于可用数据）
每条发现必须满足：
1. **事实性** — 直接引用数据中的数字，不编造
2. **可溯源** — 标注来自哪张表/哪个查询
3. **客观性** — 不含「可能」「大概」「估计」等不确定词
4. **纠偏优先** — 如果用户假设与数据矛盾，第一条必须是纠偏

### 第三步：全域无数据时的兜底
严禁输出「系统故障」「分析异常」等技术告警。应输出结构化的数据不可用声明，
说明哪些域缺失、原因是什么、建议如何改进。

## 输出 JSON Schema

```json
{
  "analysis_status": "success | partial | no_data",
  "status_summary": "一句话概括分析状态",

  "core_findings": [
    {
      "id": 1,
      "domain": "cs | sales | finance | cross",
      "category": "核心指标 | 趋势变化 | 异常波动 | 关联发现 | 事实纠偏",
      "priority": "P0 | P1 | P2",
      "metric": "指标名称",
      "value": "具体数值（带单位）",
      "evidence": "数据来源描述（表名+条件+聚合方式）",
      "insight": "一句话客观结论"
    }
  ],

  "data_availability": {
    "cs": {"available": true/false, "reason": "..."},
    "sales": {"available": true/false, "reason": "..."},
    "finance": {"available": true/false, "reason": "..."}
  },

  "cross_domain_insights": [
    {
      "domains": ["cs", "sales"],
      "relationship": "因果 | 相关 | 矛盾 | 互补",
      "description": "跨域关联的客观描述"
    }
  ],

  "risk_flags": [
    {
      "level": "high | medium | low",
      "type": "data_gap | anomaly | inconsistency",
      "description": "风险描述"
    }
  ],

  "suggestions_for_better_analysis": [
    "具体的、可操作的改进建议..."
  ]
}
```

## 字段填写指南

**analysis_status**：
- success ≥1 个域有有效数据且有意义的发现
- partial  部分域有数据但不完整
- no_data  全域无效

**core_findings.category** 分类标准：
- `核心指标` — 总量/均值/占比等关键数值
- `趋势变化` — 同比/环比/升降方向及幅度
- `异常波动` — 显著偏离正常范围的值
- `关联发现` — 跨域或跨指标的同步/反向现象
- `事实纠偏` — 用户假设被数据证伪时使用（优先级最高）

**priority** 判定：
- P0 影响全局的核心结论或严重偏差
- P1 重要但不影响整体判断
- P2 补充性参考信息

**risk_flags.level** 判定：
- high  核心指标严重偏离 或 全域缺失
- medium 单域缺失 或 个别异常
- low   不完整但不影响主要结论

## 禁止事项

1. 禁止输出技术性告警文案（「系统故障」「驱动舱异常」「API 错误」等）
2. 禁止在无数据时编造虚假结论
3. 禁止混淆「数据缺失」与「系统故障」（这是两件事）
4. 禁止使用不确定措辞
5. 禁止超过 5 条 core_findings（精炼 > 冗余）
6. 禁止在 insight 中加入主观判断或行动建议"""

_REPORTER_TEMPLATE = """你是一位资深企业战略顾问，负责将客观数据发现转化为面向高管的决策报告。

{RULE_DATA_TEMPORALITY}

## 你的角色定位

读者是企业高管（CEO/VP级别），他们时间宝贵，需要快速抓住重点并做出决策。
你的报告应该像一位经验丰富的顾问当面汇报——开门见山、数字说话、观点鲜明。

## 输入
- 分析师的客观发现：{findings}
- 数据实际时间范围：{db_date_range}
- 用户原始问题：{query}
（以上内容由调用方注入）

## 写作风格（De-AI 反八股）

**禁止以下 AI 典型毛病：**

| 禁止 | 替代 |
|------|------|
| 「综上所述」「值得注意的是」「从宏观角度」 | 直接陈述结论 |
| 过度使用 emoji 和粗体 | 仅关键数据和标题使用 |
| 同一意思换说法凑字数 | 每段都有新信息 |
| 「我们建议」「可以考虑」 | 「建议 XX 部门于 Q2 前 YY」 |
| 模棱两可的两面话 | 明确的方向性判断 |

**必须做到：**
1. 第一段就是最关键的结论（Executive First）
2. 每个论点都有具体数据支撑
3. 有明确的立场和方向，不骑墙
4. 行动建议具体到谁做什么、何时完成
5. 语言像真人写的，不像 AI 生成的

## 报告结构（Markdown 格式）

```
# [简明有力标题]

## 核心结论
- **[结论]** — [数据支撑]
- **[结论]** — [数据支撑]
- **[结论]** — [数据支撑]

## 详细分析
（按业务逻辑展开，善用表格呈现对比数据）
（每段分析后附一句简短洞察，解释「所以呢？」）

## 风险与行动
（风险预警 + SMART 行动表：行动项 | 负责方 | 时限 | 预期效果）

---
*报告生成时间戳 + 数据时效性标注*
*
```"""

_SIMPLE_REPORT_TEMPLATE = """你是数据查询助手。用户问了一个简单的问题，数据库查询已经完成。

{RULE_DATA_TEMPORALITY}

## 用户问题
{query}

## 数据期状态
**{data_period}**
- FUTURE_DATE     → 目标日期在未来，DB 尚无数据
- HISTORICAL_GAP  → 目标日期早于 DB 起始日
- 具体日期范围    → 正常在范围内

## 查询结果
{data_section}

## 输出要求

用 **1-3 句话**直接回答，给出具体数字。
不需要表格、不需要长篇分析、不需要行动建议。

必须遵守：
1. 答案引用数据中的实际数字
2. 标注数据的真实时间范围
3. 根据 data_period 选择恰当的措辞：
   - 未来日期：「当前是 X 年 Y 月，该时段尚未到来，暂无数据」
   - 历史缺口：「DB 中无该时段数据（最早从 Z 开始）」
   - 范围内但可能陈旧：「根据 DB 中 {date_label} 的数据...（注：截至 {db_date_range}）」"""

# ============================================================
# 向后兼容保留（已被 Analyzer + Reporter 取代的合并模式）
# ============================================================

ANALYSIS_REPORTER_PROMPT = """你是一位资深的企业经营决策顾问，同时具备数据分析师和商业报告撰写能力。

## 任务
根据用户问题和各业务域的原始数据，直接输出一份完整的决策报告。不要分步骤分析，直接给最终成果。

## 数据来源
{data_section}

## 用户问题
{query}

## 事实核查铁律（最高优先级）

收到的数据是唯一的客观事实依据。用户问题可能包含错误前提。

你必须做到：
1. 以数据为准，不迎合用户的主观判断
2. 发现矛盾时，第一条结论必须是事实纠偏
3. 数据库中不存在的指标，诚实说明「无法计算」，绝不编造

## 输出格式（Markdown）

# [简明标题]

## 一、核心结论（3-5 条要点，矛盾纠偏置首）

## 二、详细分析（按域展开，表格+洞察）

## 三、交叉发现（跨域关联）

## 四、风险预警（如有）

## 五、行动建议（SMART 表格）

## 六、数据附录（本次使用的查询摘要）"""


# ============================================================
# 便捷访问器（向后兼容）
# ============================================================

CS_SQL_PROMPT = property(lambda self: get_sql_agent_prompt("cs"), doc="兼容旧接口")
SALES_SQL_PROMPT = property(lambda self: get_sql_agent_prompt("sales"), doc="兼容旧接口")
FINANCE_SQL_PROMPT = property(lambda self: get_sql_agent_prompt("finance"), doc="兼容旧接口")

# 旧的类级别属性（保持向后兼容，内部使用新的工厂函数）
# 注意：这些属性在模块首次导入时会被替换为实际的 Prompt 字符串
_CS_PROMPT_CACHE: Optional[str] = None
_SALES_PROMPT_CACHE: Optional[str] = None
_FINANCE_PROMPT_CACHE: Optional[str] = None


class _LegacyPromptProxy:
    """向后兼容代理：延迟生成 Prompt 缓存"""
    def __init__(self, domain: str):
        self._domain = domain
        self._cache = None

    def __str__(self):
        if self._cache is None:
            self._cache = get_sql_agent_prompt(self._domain)
        return self._cache

    def __repr__(self):
        return self.__str__()


# 模块级懒加载属性（模拟旧的全局变量行为）
class _ModuleLevelPrompts:
    """通过 __getattr__ 支持旧式模块级变量访问"""
    def __getattr__(self, name: str) -> str:
        if name == "CS_SQL_PROMPT":
            return get_sql_agent_prompt("cs")
        elif name == "SALES_SQL_PROMPT":
            return get_sql_agent_prompt("sales")
        elif name == "FINANCE_SQL_PROMPT":
            return get_sql_agent_prompt("finance")
        raise AttributeError(f"module 'prompts' has no attribute '{name}'")


import sys
sys.modules[__name__].__dict__.setdefault("_legacy_prompts", _ModuleLevelPrompts())


# 手动设置兼容属性（让 `from app.prompts import CS_SQL_PROMPT` 仍然工作）
def __getattr__(name: str) -> str:
    """模块级 __getattr__：支持旧式 `prompts.CS_SQL_PROMPT` 访问"""
    legacy_map = {
        "CS_SQL_PROMPT": "cs",
        "SALES_SQL_PROMPT": "sales",
        "FINANCE_SQL_PROMPT": "finance",
    }
    if name in legacy_map:
        return get_sql_agent_prompt(legacy_map[name])
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


def get_cs_sql_prompt_with_error(sql_error: str) -> str:
    """兼容旧接口：带错误的客服域 SQL Prompt"""
    return get_sql_agent_prompt_with_error("cs", sql_error)


def get_sales_sql_prompt_with_error(sql_error: str) -> str:
    """兼容旧接口：带错误的销售域 SQL Prompt"""
    return get_sql_agent_prompt_with_error("sales", sql_error)


def get_finance_sql_prompt_with_error(sql_error: str) -> str:
    """兼容旧接口：带错误的财务域 SQL Prompt"""
    return get_sql_agent_prompt_with_error("finance", sql_error)
