"""Decision-Dashboard LangGraph 全局状态字典

DashboardState 是整个多智能体系统的「共享账本」，
每个 Node 纯函数读入 state 字典并返回部分/完整更新。
"""

from typing import TypedDict, Optional, List, Any, Annotated
from operator import add


def _merge_errors(a: Optional[str], b: Optional[str]) -> Optional[str]:
    """
    合并两个错误字符串（用于并行节点场景）。

    规则：
      - 任一非 None 则保留（优先返回有内容的）
      - 都非 None 时用分号拼接
      - 都 None 返回 None
    """
    if a and b:
        return f"{a}; {b}"
    return a or b


def _max_retry(a: int, b: int) -> int:
    """取两个重试计数的最大值（用于 Annotated reducer）"""
    return max(a, b)


class DashboardState(TypedDict, total=False):
    """
    经营决策驾驶舱 LangGraph 全局状态

    Attributes:
        query:           用户原始问题
        router_intent:   路由节点输出的意图列表（如 ["cs", "sales"]）
        cs_sql:          客服域生成的 SQL 语句
        sales_sql:       销售域生成的 SQL 语句
        finance_sql:     财务域生成的 SQL 语句
        cs_data:         客服域查询返回的数据（JSON 字符串）
        sales_data:      销售域查询返回的数据
        finance_data:    财务域查询返回的数据
        sql_error:       SQL 执行错误信息（Annotated，支持并行合并）
        retry_count:     当前重试计数（Annotated，取最大值）
        final_report:    最终分析报告（Markdown 格式）
        run_logs:        累加运行日志（Annotated reducer，自动 append 合并）
    """

    # ---- 用户输入 ----
    query: str

    # ---- 路由结果 ----
    router_intent: List[str]
    query_complexity: str  # "simple"（快速通道）或 "full"（完整分析流水线）
    data_period: str       # 数据库实际时间范围（如 "2024-Q1~Q3"），由 Router 输出

    # ---- 各域 SQL 与数据 ----
    cs_sql: Optional[str]
    sales_sql: Optional[str]
    finance_sql: Optional[str]

    cs_data: Optional[str]
    sales_data: Optional[str]
    finance_data: Optional[str]

    # ---- 自纠错机制（每个域独立错误字段，支持并行执行）----
    cs_sql_error: Optional[str]
    sales_sql_error: Optional[str]
    finance_sql_error: Optional[str]
    retry_count: Annotated[int, _max_retry]

    # ---- 输出 ----
    analysis_json: Optional[str]     # Analyzer 节点的结构化 JSON 发现（Map 阶段产物）
    final_report: Optional[str]      # Reporter 节点的最终 Markdown 报告

    # ---- 日志（使用 Annotated reducer 实现累加）----
    run_logs: Annotated[List[str], add]
