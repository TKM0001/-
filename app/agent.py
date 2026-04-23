"""
Decision-Dashboard LangGraph 工作流编排

组装 StateGraph，定义：
  - 节点注册
  - 条件边路由（router → 各域 Agent）
  - 自纠错循环边（Agent → 重试 / 汇聚）
  - 线性流水线（Analyzer → Reporter → END）
"""

from typing import Literal, List

from langgraph.graph import StateGraph, END

from .config import settings
from .state import DashboardState
from .nodes import (
    router_node,
    cs_sql_agent, sales_sql_agent, finance_sql_agent,
    analyzer_node, reporter_node,        # 新：Map-Reduce 解耦架构
    simple_report_node,                 # 新：简单查询快速通道
    analyze_and_report,                  # 旧：向后兼容
)


# ============================================================
# 路由函数：意图分发
# ============================================================

def route_by_intent(state: DashboardState) -> str | List[str]:
    """
    根据 router_intent 分发到对应域 Agent。
    
    特殊处理：
    - 如果 router_intent 为空列表，说明数据过期或其他原因无法分析，直接返回 "END"
    - 否则返回 domains 列表，分发到各域 Agent
    """
    intents = state.get("router_intent", [])
    if not intents:
        return "END"  # 数据过期，直接结束
    return intents[0] if len(intents) == 1 else intents  # 单个返回字符串，多个返回列表


def route_by_complexity(state: DashboardState) -> str:
    """
    根据查询复杂度决定后续路径：
      - "simple" → simple_report_node（快速通道，跳过深度分析）
      - "full"  → analyzer_node（完整 Map-Reduce 分析流水线）
    """
    complexity = state.get("query_complexity", "full")
    if complexity == "simple":
        return "simple_report_node"
    return "analyzer_node"


# ============================================================
# 自纠错条件判断函数（每个域独立）
# ============================================================

def check_cs_error(state: DashboardState) -> str:
    """客服域 SQL 错误检查 → 决定重试或前进"""
    if state.get("cs_sql_error") and (state.get("retry_count", 0)) < settings.max_retry:
        return "cs_agent"
    # 无错误或重试耗尽 → 根据复杂度分流
    if state.get("query_complexity") == "simple":
        return "simple_report_node"
    return "analyzer_node"


def check_sales_error(state: DashboardState) -> str:
    """销售域 SQL 错误检查 → 决定重试或前进"""
    if state.get("sales_sql_error") and (state.get("retry_count", 0)) < settings.max_retry:
        return "sales_agent"
    if state.get("query_complexity") == "simple":
        return "simple_report_node"
    return "analyzer_node"


def check_finance_error(state: DashboardState) -> str:
    """财务域 SQL 错误检查 → 决定重试或前进"""
    if state.get("finance_sql_error") and (state.get("retry_count", 0)) < settings.max_retry:
        return "finance_agent"
    if state.get("query_complexity") == "simple":
        return "simple_report_node"
    return "analyzer_node"


# ============================================================
# 图构建与编译
# ============================================================

def build_graph() -> StateGraph:
    """
    构建完整的 Decision-Dashboard 多智能体工作流图。

    流程拓扑（含快速通道）：

        router_node ──┬── cs_agent ──(error+retry<3)──→ cs_agent
                      ├── sales_agent ──(error+retry<3)──→ sales_agent
                      └── finance_agent ──(error+retry<3)──→ finance_agent
                        │                    │                     │
                        ▼                    ▼                     ▼
                   ┌──── route_by_complexity ◄────────────────────┐
                   │                                               │
              "simple" → simple_report_node → END                  │
                   │                    （1次LLM，~10s）           │
                   │                                               │
               "full"                                            │
                   ↓                                             │
              analyzer_node (Map)                                  │
                   ↓                                             │
              reporter_node (Reduce)                              │
                   ↓                                             │
                  END ◄──────────────────────────────────────────┘

    快速通道优势：
      - Simple 查询：Router→Agent(s)→SimpleReport = 2-3次 LLM 调用，约 10-15s
      - Full 分析：Router→Agents→Analyzer→Reporter = 4-5次 LLM 调用，约 30-50s
      - 节省：简单查询省掉 Analyzer+Reporter 2次调用，约 15-20s
    """
    graph = StateGraph(DashboardState)

    # ---- 注册所有节点 ----
    graph.add_node("router_node", router_node)
    graph.add_node("cs_agent", cs_sql_agent)
    graph.add_node("sales_agent", sales_sql_agent)
    graph.add_node("finance_agent", finance_sql_agent)
    graph.add_node("simple_report_node", simple_report_node)   # 新：快速通道
    graph.add_node("analyzer_node", analyzer_node)             # Map: 客观数据提炼
    graph.add_node("reporter_node", reporter_node)             # Reduce: 报告生成

    # ---- 设置入口 ----
    graph.set_entry_point("router_node")

    # ---- 路由器 → 各域 Agent（条件边，支持并行）----
    graph.add_conditional_edges(
        "router_node",
        route_by_intent,
        {
            "cs": "cs_agent",
            "sales": "sales_agent",
            "finance": "finance_agent",
            "END": END,  # 数据过期，直接结束
        },
    )

    # ---- 各域 Agent → 自纠错循环 或 汇聚到下游节点 ----
    # 条件函数返回值:
    #   - 有错误且重试未耗尽 → "{domain}_agent" (自纠错循环)
    #   - 无错误/重试耗尽 + complexity=simple → "simple_report_node"
    #   - 无错误/重试耗尽 + complexity=full  → "analyzer_node"
    graph.add_conditional_edges(
        "cs_agent",
        check_cs_error,
        {"cs_agent": "cs_agent", "analyzer_node": "analyzer_node",
         "simple_report_node": "simple_report_node"},
    )
    graph.add_conditional_edges(
        "sales_agent",
        check_sales_error,
        {"sales_agent": "sales_agent", "analyzer_node": "analyzer_node",
         "simple_report_node": "simple_report_node"},
    )
    graph.add_conditional_edges(
        "finance_agent",
        check_finance_error,
        {"finance_agent": "finance_agent", "analyzer_node": "analyzer_node",
         "simple_report_node": "simple_report_node"},
    )

    # ---- 终局路径 ----
    graph.add_edge("simple_report_node", END)           # 快速通道终点
    graph.add_edge("analyzer_node", "reporter_node")     # Map → Reduce
    graph.add_edge("reporter_node", END)                 # 分析流水线终点

    return graph


# ============================================================
# 编译后的全局图实例（可直接 invoke / ainvoke）
# ============================================================

compiled_graph = build_graph().compile()
