"""
Decision-Dashboard LangGraph 智能节点

所有 Node 均为纯函数：
  - 入参：state: DashboardState
  - 出参：dict（部分/完整 State 更新）
"""

import json
import re
from typing import Callable, Optional

from langchain_openai import ChatOpenAI
from langchain_core.messages import AIMessage
from pydantic.types import SecretStr

from .config import settings
from .prompts import (
    get_router_prompt,
    get_sql_agent_prompt,
    get_sql_agent_prompt_with_error,
    get_analyzer_prompt,
    get_reporter_prompt,
    get_simple_report_prompt,
    ANALYSIS_REPORTER_PROMPT,
)
from .state import DashboardState
from .tools import safe_execute


# ============================================================
# LLM 单例（复用连接池，避免每次调用重建实例）
# ============================================================

_llm_instance: Optional[ChatOpenAI] = None


def _get_llm() -> ChatOpenAI:
    """获取 LLM 单例实例（全局复用，避免重复创建）"""
    global _llm_instance
    if _llm_instance is None:
        _llm_instance = ChatOpenAI(
            api_key=SecretStr(settings.llm.api_key),
            model=settings.llm.model,
            temperature=settings.llm.temperature,
            base_url=settings.llm.base_url if settings.llm.base_url else None,
        )
    return _llm_instance


# ============================================================
# SQL 有效性预检测（防止 LLM 输出非 SQL 文本）
# ============================================================

_SQL_START_PATTERN = re.compile(
    r"^\s*(SELECT|WITH|EXPLAIN|SHOW|DESCRIBE|DESC)\b",
    re.IGNORECASE,
)
_NON_SQL_PATTERNS = [
    re.compile(r"^无法生成", re.IGNORECASE),
    re.compile(r"^对不起", re.IGNORECASE),
    re.compile(r"^抱歉", re.IGNORECASE),
    re.compile(r"^我无法", re.IGNORECASE),
    re.compile(r"^该表|这张表|这些表中不包含", re.IGNORECASE),
    re.compile(r"^说明|原因：", re.IGNORECASE),
    re.compile(r"^.+原因$", re.IGNORECASE),  # 以"原因"结尾的句子
]

# 匹配 SELECT '长中文解释' as alias 类型的伪 SQL
# 检测规则：SELECT 后紧跟一个字符串字面量，且该字符串中包含大量中文字符（>6个汉字）
# 这类语句通常是 LLM 用 SELECT 包装解释文本，而非真正的数据查询
def _is_fake_sql_with_chinese_literal(sql: str) -> bool:
    """检测是否为 SELECT '中文解释文本' 类型的伪 SQL"""
    stripped = sql.strip()
    # 匹配 SELECT '...' / SELECT "..." 中的字符串值
    literal_pattern = re.compile(
        r"""(?x:
          SELECT\s+
          ['"]                # 引号开始
          ([^'"]+)            # 捕获组：引号内的内容
          ['"]                # 引号结束
        )""",
        re.IGNORECASE,
    )
    match = literal_pattern.match(stripped)
    if not match:
        return False
    content = match.group(1)
    chinese_count = len(re.findall(r"[\u4e00-\u9fff]", content))
    # 如果引号内含 3 个及以上汉字，判定为伪 SQL（LLM 用 SELECT 包装解释文本）
    return chinese_count >= 3


def _has_chinese_content(sql: str) -> bool:
    """
    检测 SQL 中是否包含可疑的中文内容（非注释）。
    
    优化：放宽验证标准，只拦截明显的伪 SQL
    
    允许的情况：
    - 纯 ASCII 的正常 SQL
    - WHERE 条件中的中文字符串值（如 status='已完成'）
    
    拦截的情况：
    - SELECT 后紧跟中文长文本（如 SELECT '这是解释' as xxx）
    - AS 别名是中文
    """
    stripped = sql.strip()
    
    # 移除注释
    lines = []
    for line in stripped.split("\n"):
        if line.strip().startswith("--"):
            continue
        lines.append(line)
    cleaned = "\n".join(lines)
    
    # 只检测 SELECT 后紧跟长中文的情况（伪 SQL）
    # 允许 WHERE 条件中的中文值
    _FAKE_SQL_PATTERN = re.compile(
        r"""(?x:
          ^SELECT\s+
          ['"]                # 引号开始
          ([^'"]{10,})        # 引号内内容超过 10 字符
          ['"]                # 引号结束
          \s+AS\s+            # AS 别名
        )""",
        re.IGNORECASE,
    )
    
    if _FAKE_SQL_PATTERN.match(cleaned):
        return True
    
    # 检测 AS 后紧跟中文别名（超过 3 个汉字）
    _CHINESE_ALIAS_PATTERN = re.compile(
        r"AS\s+['\"]?[\u4e00-\u9fff]{3,}",
        re.IGNORECASE
    )
    if _CHINESE_ALIAS_PATTERN.search(cleaned):
        return True
    
    return False


def _is_valid_sql(text: str) -> bool:
    """
    检测文本是否为有效的 SQL 语句。

    通过条件：
      1. 以 SELECT / WITH 等关键字开头
      2. 不匹配已知的非 SQL 文本模式（如中文解释、拒绝回答等）
      3. 不包含大量中文字符（疑似伪SQL）
      4. 不是 SELECT '中文解释' as alias 的伪 SQL
    """
    stripped = text.strip()
    if not stripped or len(stripped) < 6:
        return False

    # 正面检查：必须以 SQL 关键字开头
    if not _SQL_START_PATTERN.match(stripped):
        return False

    # 负面检查0：检测 SELECT '中文长句' as xxx 的伪 SQL 包装模式
    if _is_fake_sql_with_chinese_literal(stripped):
        return False

    # 负面检查1：不能匹配非 SQL 拒绝/解释模式
    for pat in _NON_SQL_PATTERNS:
        if pat.match(stripped):
            return False

    # 负面检查2：不能包含大量中文内容（疑似压力下生成的伪SQL）
    if _has_chinese_content(stripped):
        return False

    return True


# ============================================================
# 工厂函数：生成域取数节点
# ============================================================

def _create_sql_agent(
    domain: str,
    db_name: str,
    sql_key: str,
    data_key: str,
    error_key: str,
) -> Callable[[DashboardState], dict]:
    """
    创建域专属 SQL Agent 节点

    Args:
        domain:           域名称 (cs / sales / finance)
        db_name:          对应数据库名
        sql_key:          state 中存储 SQL 的 key
        data_key:         state 中存储查询结果的 key
        error_key:        state 中存储该域错误信息的 key（域独立，支持并行）
    """

    def agent_node(state: DashboardState) -> dict:
        llm = _get_llm()
        query: str = state.get("query", "")  # type: ignore[assignment]
        sql_error = state.get(error_key)
        retry_count = state.get("retry_count", 0)

        log_prefix = f"[{domain.upper()} Agent]"

        # ---- 根据是否报错选择提示词（从工厂函数动态生成）----
        if sql_error:
            prompt = get_sql_agent_prompt_with_error(domain, sql_error)
            print(f"{log_prefix} 第 {retry_count + 1} 次重试 (错误: {sql_error[:80]}...)")
        else:
            prompt = get_sql_agent_prompt(domain)
            print(f"{log_prefix} 首次执行")

        # ---- 调用 LLM 生成 SQL ----
        try:
            response: AIMessage = llm.invoke(prompt + f"\n\n用户问题：{query}")
            generated_sql = response.content if isinstance(response.content, str) else str(response.content)
            # 清理可能包裹的 markdown 代码块标记
            if generated_sql.startswith("```"):
                lines = generated_sql.split("\n")
                generated_sql = "\n".join(
                    line for line in lines[1:]
                    if not line.strip().startswith("```")
                ).strip()
        except Exception as e:
            error_msg = f"LLM调用失败: {e}"
            print(f"{log_prefix} {error_msg}")
            return {
                error_key: error_msg,
                "retry_count": retry_count + 1,
                "run_logs": [f"{log_prefix} LLM 调用异常: {error_msg}"],
            }

        print(f"{log_prefix} 生成SQL: {generated_sql[:100]}...")

        # ---- SQL 有效性预检测 ----
        if not _is_valid_sql(generated_sql):
            # 检测是否为"域无关数据"的拒绝性输出（如 SELECT '数据不足...'）
            # 此类情况重试无效，应直接标记为无数据并终止
            _IRRELEVANT_KEYWORDS = ["数据不足", "无法分析", "没有相关", "不包含销售",
                                   "不包含订单", "不包含收入", "域中没有", "该域无"]
            is_irrelevant = any(kw in generated_sql for kw in _IRRELEVANT_KEYWORDS)

            invalid_msg = (
                f"输出内容不是有效的SQL语句(以非SQL关键字开头或为解释文本)。"
                f"请只输出一条以 SELECT/WITH 开头的SQL语句，不要输出任何中文解释。"
            )
            print(f"{log_prefix} ⚠️ 非SQL文本检测拦截: {generated_sql[:60]}...")

            if is_irrelevant or retry_count >= settings.max_retry - 1:
                # 域无关数据或已多次重试 → 优雅降级，不再浪费重试次数
                print(f"{log_prefix} 📍 域无关/重试耗尽，降级为空数据")
                return {
                    sql_key: None,
                    data_key: '{"message": "该域无相关数据（问题与当前数据表不匹配）"}',
                    error_key: None,  # 清除错误，避免继续触发自纠错循环
                    "retry_count": settings.max_retry,  # 耗尽重试，强制前进到下游节点
                    "run_logs": [
                        f"{log_prefix} 域数据与问题不相关，跳过此域",
                        f"  原始输出: {generated_sql[:100]}...",
                    ],
                }

            return {
                error_key: f"NON_SQL_DETECTED: {invalid_msg}",
                "retry_count": retry_count + 1,
                "run_logs": [
                    f"{log_prefix} 检测到非SQL文本输出",
                    f"  内容: {generated_sql[:120]}...",
                ],
            }

        # ---- 执行 SQL ----
        result = safe_execute(db_name, generated_sql)

        # ---- 判断执行结果 ----
        if result.startswith("SQL_ERROR:") or result.startswith("SECURITY_WARNING:"):
            print(f"{log_prefix} 执行失败: {result[:100]}...")
            return {
                sql_key: generated_sql,
                error_key: result,
                "retry_count": retry_count + 1,
                "run_logs": [
                    f"{log_prefix} SQL 执行失败",
                    f"  SQL: {generated_sql[:120]}...",
                    f"  错误: {result}",
                ],
            }

        # 执行成功
        print(f"{log_prefix} 查询成功，数据已存入 {data_key}")
        return {
            sql_key: generated_sql,
            data_key: result,
            error_key: None,
            "run_logs": [
                f"{log_prefix} SQL 执行成功",
                f"  SQL: {generated_sql[:120]}...",
            ],
        }

    return agent_node


# ============================================================
# 公共节点实例
# ============================================================

def router_node(state: DashboardState) -> dict:
    """
    意图路由节点

    分析用户问题，决定需要调用哪些数据域的 Agent。
    同时检查数据时效性，如果数据过期且用户问的是时效性问题则返回警告。
    """
    from .tools import detect_db_date_range, get_current_time_info
    from datetime import datetime
    import re
    
    llm = _get_llm()
    query: str = state.get("query", "")  # type: ignore[assignment]

    print(f"[Router] 分析问题：{query[:60]}...")
    
    # 获取时间信息
    db_date_range = detect_db_date_range()
    current_time = get_current_time_info()
    
    # 检查数据时效性
    db_match = re.search(r'(\d{4})-(\d{2})-(\d{2})', db_date_range)
    current_match = re.search(r'(\d{4})-(\d{2})-(\d{2})', current_time)
    
    # 判断用户是否询问时效性问题（当前季度、今年、最近等）
    time_sensitive_patterns = [
        r'当前季度', r'本季度', r'这个季度', r'今[年天月日]',
        r'最近', r'最新', r'近期', r'近.*[季度月年]',
        r'本 [年月]', r'这 [年月]', r'本季', r'今年', r'今年'
    ]
    is_time_sensitive = any(re.search(pattern, query) for pattern in time_sensitive_patterns)
    
    if db_match and current_match and is_time_sensitive:
        db_year, db_month, db_day = map(int, db_match.groups())
        cur_year, cur_month, cur_day = map(int, current_match.groups())
        
        db_date = datetime(db_year, db_month, db_day)
        current_date = datetime(cur_year, cur_month, cur_day)
    
        # 计算季度差
        quarters_diff = (current_date.year - db_date.year) * 4 + \
                       (current_date.month - db_date.month) // 3
        
        # 如果过期超过 2 个季度，且用户问的是时效性问题，返回警告
        if quarters_diff > 2:
            current_date_str = current_time.split('\n')[0] if '\n' in current_time else current_time
            warning = f"""# 数据时效性警告

## 时间状态说明
- **数据库最新数据**: {db_date_range}
- **当前系统时间**: {current_date_str}
- **数据过期时长**: {quarters_diff} 个季度

## 重要提示
由于数据库更新滞后已超过 **{quarters_diff} 个季度**，无法对以下问题进行有效分析：
- "当前季度"、"本季度"、"今年"等时效性问题
- "最新趋势"、"近期变化"等需要最新数据的分析

## 建议操作
1. **更新数据库**: 请联系数据团队同步最新业务数据
2. **历史分析**: 如需分析 {db_date_range} 期间的历史数据，请明确指定时间范围
3. **示例问题**: 
   - [OK] "2024 年 Q3 各品类销售表现如何？"
   - [OK] "对比 2024 年 Q1-Q3 的销售趋势"
   - [X] "这个季度销量为什么下降？" (无 2026 年数据)

---
*注：系统检测到数据时效性不足，已自动暂停深度分析以避免误导决策。*"""
            print(f"[Router] 数据过期{quarters_diff}个季度，返回美化警告")
            
            return {
                "router_intent": [],
                "query_complexity": "simple",
                "data_period": db_date_range,
                "run_logs": [f"[Router] 数据过期{quarters_diff}个季度，返回警告"],
                "_early_warning": warning,
                "final_report": warning,
            }

    try:
        response = llm.invoke(
            get_router_prompt() + f"\n\n用户问题：{query}"
        )
        intent_text = response.content if isinstance(response.content, str) else str(response.content)
        # 清理 markdown 包裹
        if intent_text.startswith("```"):
            lines = intent_text.split("\n")
            intent_text = "\n".join(
                l for l in lines[1:] if not l.strip().startswith("```")
            ).strip()

        parsed = json.loads(intent_text)
        # 兼容新旧格式：
        #   新格式: {"domains": ["cs", "sales"], "complexity": "simple"}
        #   旧格式: ["cs", "sales"]
        if isinstance(parsed, dict):
            intents = parsed.get("domains", [])
            complexity = parsed.get("complexity", "full")
            data_period = parsed.get("data_period", "2024-Q1~Q3")
            if not intents:
                intents = ["cs", "sales", "finance"]
            return {
                "router_intent": intents,
                "query_complexity": complexity,
                "data_period": data_period,
                "run_logs": [f"[Router] 问题 → {intents} (复杂度: {complexity}, 数据期: {data_period})"],
            }
        elif isinstance(parsed, str):
            intents = [parsed]
        else:
            intents = parsed
    except Exception as e:
        print(f"[Router] 解析失败: {e}, 默认全路由(full模式)")
        intents = ["cs", "sales", "finance"]
        return {
            "router_intent": intents,
            "query_complexity": "full",
            "run_logs": [f"[Router] 解析失败，默认全路由: {intents}"],
        }

    print(f"[Router] 路由结果: {intents}")
    return {
        "router_intent": intents,
        "query_complexity": "full",
        "run_logs": [f"[Router] 问题 → {intents}"],
    }


# 通过工厂函数创建三个域 Agent 节点
cs_sql_agent = _create_sql_agent(
    domain="cs",
    db_name="cs",
    sql_key="cs_sql",
    data_key="cs_data",
    error_key="cs_sql_error",
)

sales_sql_agent = _create_sql_agent(
    domain="sales",
    db_name="sales",
    sql_key="sales_sql",
    data_key="sales_data",
    error_key="sales_sql_error",
)

finance_sql_agent = _create_sql_agent(
    domain="finance",
    db_name="finance",
    sql_key="finance_sql",
    data_key="finance_data",
    error_key="finance_sql_error",
)


# ============================================================
# Analyzer 节点（Map 阶段）：客观数据提炼
# ============================================================

def analyzer_node(state: DashboardState) -> dict:
    """
    数据分析引擎（Map 阶段）。

    从三域原始数据中提炼出结构化的客观发现（JSON 格式），
    不做任何主观修饰，纯事实驱动。
    输出 → state["analysis_json"] 供 Reporter 节点消费。
    """
    llm = _get_llm()
    query: str = state.get("query", "")  # type: ignore[assignment]

    cs_data = state.get("cs_data") or "无数据"
    sales_data = state.get("sales_data") or "无数据"
    finance_data = state.get("finance_data") or "无数据"

    # 安全截断（对象级，不破坏 JSON 结构）
    max_items = 30

    def _trim(data: str, label: str) -> str:
        try:
            parsed = json.loads(data)
        except (json.JSONDecodeError, TypeError):
            trimmed = data[:500]
            if len(data) > 500:
                trimmed += f"\n... (共 {len(data)} 字符，已截断)"
            return f"### {label}\n```\n{trimmed}\n```"

        if isinstance(parsed, dict) and "data" in parsed:
            items = parsed["data"]
            if isinstance(items, list) and len(items) > max_items:
                warning = parsed.pop("_warning", None)
                truncated = items[:max_items]
                result = {
                    "data": truncated,
                    "_truncated": f"原 {len(items)} 条，显示前 {max_items} 条",
                }
                if warning:
                    result["_original_warning"] = warning
                return f"### {label}\n```json\n{json.dumps(result, ensure_ascii=False, indent=2)}\n```"

        if isinstance(parsed, list) and len(parsed) > max_items:
            result = {
                "data": parsed[:max_items],
                "_truncated": f"原 {len(parsed)} 条，显示前 {max_items} 条",
            }
            return f"### {label}\n```json\n{json.dumps(result, ensure_ascii=False, indent=2)}\n```"

        return f"### {label}\n```json\n{json.dumps(parsed, ensure_ascii=False, indent=2)}\n```"

    data_section = "\n\n".join([
        _trim(cs_data, "客服域 (CS)"),
        _trim(sales_data, "销售域 (Sales)"),
        _trim(finance_data, "财务域 (Finance)"),
    ])

    # 使用 replace 而非 format，避免与 Prompt 中 JSON 示例的 { } 冲突
    prompt = get_analyzer_prompt()
    prompt = prompt.replace("{data_section}", data_section)
    prompt = prompt.replace("{query}", query)

    print("[Analyzer] 开始客观数据提炼...")
    try:
        response = llm.invoke(prompt)
        analysis_json = response.content if isinstance(response.content, str) else str(response.content)
        # 清理可能的 markdown 包裹
        if analysis_json.startswith("```"):
            lines = analysis_json.split("\n")
            analysis_json = "\n".join(
                l for l in lines[1:] if not l.strip().startswith("```")
            ).strip()
    except Exception as e:
        analysis_json = json.dumps({
            "core_findings": [],
            "error": str(e),
            "raw_cs": cs_data[:300],
            "raw_sales": sales_data[:300],
            "raw_finance": finance_data[:300],
        }, ensure_ascii=False)
        print(f"[Analyzer] 错误: {e}")

    print("[Analyzer] 完成")
    return {
        "analysis_json": analysis_json,
        "run_logs": ["[Analyzer] 客观发现已提取"],
    }


# ============================================================
# Reporter 节点（Reduce 阶段）：专业报告生成
# ============================================================

def reporter_node(state: DashboardState) -> dict:
    """
    报告生成器（Reduce 阶段）。

    接收 Analyzer 提炼的结构化发现，加载 De-AI 反八股风格 Prompt，
    输出面向高管的最终 Markdown 决策报告。
    """
    llm = _get_llm()
    query: str = state.get("query", "")  # type: ignore[assignment]
    findings = state.get("analysis_json", "{}") or "{}"

    # 使用 replace 而非 format，避免与 Prompt 中 JSON 示例的 { } 冲突
    prompt = get_reporter_prompt()
    prompt = prompt.replace("{findings}", findings)
    prompt = prompt.replace("{query}", query)

    print("[Reporter] 开始生成决策报告...")
    try:
        response = llm.invoke(prompt)
        final_report = response.content
    except Exception as e:
        final_report = (
            f"# 报告生成失败\n\n错误信息: {e}\n\n## 分析师原始输出\n\n"
            f"```json\n{(findings or '{}')[:1000]}\n```"
        )
        print(f"[Reporter] 错误: {e}")

    print("[Reporter] 完成")
    return {
        "final_report": final_report,
        "_analysis": findings,  # 兼容旧字段
        "run_logs": ["[Reporter] 决策报告已生成"],
    }


# ============================================================
# Simple Report 节点（快速通道：简单查询直接回答）
# ============================================================

def simple_report_node(state: DashboardState) -> dict:
    """
    简单查询快速通道节点。

    用于 simple 复杂度问题（单值查询/明细列出等），
    跳过 Analyzer+Reporter 的深度分析，直接用 1-3 句话回答。
    相比全流程节省 2 次 LLM 调用 + ~15s 延迟。
    """
    llm = _get_llm()
    query: str = state.get("query", "")  # type: ignore[assignment]

    cs_data = state.get("cs_data") or "无数据"
    sales_data = state.get("sales_data") or "无数据"
    finance_data = state.get("finance_data") or "无数据"

    # 简单拼接各域原始数据（不做 _trim 深度处理，简单查询数据量本就小）
    parts = []
    if cs_data and cs_data != "无数据":
        parts.append(f"**客服域 (CS):**\n```json\n{cs_data[:2000]}\n```")
    if sales_data and sales_data != "无数据":
        parts.append(f"**销售域 (Sales):**\n```json\n{sales_data[:2000]}\n```")
    if finance_data and finance_data != "无数据":
        parts.append(f"**财务域 (Finance):**\n```json\n{finance_data[:2000]}\n```")

    data_section = "\n\n".join(parts) if parts else "无查询结果。"

    prompt = get_simple_report_prompt(
        query=query,
        data_period=state.get("data_period", "unknown"),
        data_section=data_section,
    )

    print("[SimpleReport] 快速通道 — 直接生成简短回答...")
    try:
        response = llm.invoke(prompt)
        final_report = response.content
    except Exception as e:
        final_report = f"查询完成，但生成回复时出错: {e}\n\n原始数据:\n{data_section[:500]}"
        print(f"[SimpleReport] 错误: {e}")

    print("[SimpleReport] 完成")
    return {
        "final_report": final_report,
        "_analysis": final_report,  # 兼容字段
        "run_logs": ["[SimpleReport] 快速通道回答已生成"],
    }


# ============================================================
# 向后兼容：合并节点（保留给不想拆分的调用方）
# ============================================================

def analyze_and_report(state: DashboardState) -> dict:
    """
    向后兼容的合并节点（一步完成分析+报告）。

    新代码应使用 analyzer_node + reporter_node 分离模式，
    此函数仅保留用于快速测试或向后兼容场景。
    """
    llm = _get_llm()
    query: str = state.get("query", "")  # type: ignore[assignment]

    cs_data = state.get("cs_data") or "无数据"
    sales_data = state.get("sales_data") or "无数据"
    finance_data = state.get("finance_data") or "无数据"

    # 安全截断：在对象层面截断，避免破坏 JSON 结构
    max_items = 30  # 每个域最多保留 N 条记录

    def _trim(data: str, label: str) -> str:
        """安全截断 JSON 数据：先反序列化→对象级截断→再序列化"""
        try:
            parsed = json.loads(data)
        except (json.JSONDecodeError, TypeError):
            # 非JSON格式（如"无数据"/错误消息），直接按字符截断
            trimmed = data[:500]
            if len(data) > 500:
                trimmed += f"\n... (共 {len(data)} 字符，已截断)"
            return f"### {label}\n```\n{trimmed}\n```"

        # 处理 {"data": [...], "_warning": ...} 格式
        if isinstance(parsed, dict) and "data" in parsed:
            items = parsed["data"]
            if isinstance(items, list) and len(items) > max_items:
                warning = parsed.pop("_warning", None)
                truncated = items[:max_items]
                result = {
                    "data": truncated,
                    "_truncated": f"原 {len(items)} 条，显示前 {max_items} 条",
                }
                if warning:
                    result["_original_warning"] = warning
                return f"### {label}\n```json\n{json.dumps(result, ensure_ascii=False, indent=2)}\n```"

        # 处理纯列表 [{"id":1,...}, ...]
        if isinstance(parsed, list) and len(parsed) > max_items:
            result = {
                "data": parsed[:max_items],
                "_truncated": f"原 {len(parsed)} 条，显示前 {max_items} 条",
            }
            return f"### {label}\n```json\n{json.dumps(result, ensure_ascii=False, indent=2)}\n```"

        # 未超出限制，原样返回（美化输出）
        return f"### {label}\n```json\n{json.dumps(parsed, ensure_ascii=False, indent=2)}\n```"

    data_section = "\n\n".join([
        _trim(cs_data, "客服域 (CS)"),
        _trim(sales_data, "销售域 (Sales)"),
        _trim(finance_data, "财务域 (Finance)"),
    ])

    # 根据路由意图动态生成 domain_section 占位符
    intents = state.get("router_intent", [])
    domain_labels = {"cs": "客服", "sales": "销售", "finance": "财务"}
    domain_section = "/".join([domain_labels.get(i, i) for i in intents]) if intents else "各业务域"

    # 使用 replace 而非 format，避免与 Prompt 中 JSON 示例的 { } 冲突
    prompt = ANALYSIS_REPORTER_PROMPT
    prompt = prompt.replace("{data_section}", data_section)
    prompt = prompt.replace("{query}", query)
    prompt = prompt.replace("{domain_section}", domain_section)

    print("[Analyzer+Reporter] 开始分析并生成报告...")
    try:
        response = llm.invoke(prompt)
        final_report = response.content
    except Exception as e:
        final_report = (
            f"# 报告生成失败\n\n错误信息: {e}\n\n## 原始数据\n\n"
            f"**客服域:**\n{cs_data[:500] if len(cs_data) > 500 else cs_data}\n\n"
            f"**销售域:**\n{sales_data[:500] if len(sales_data) > 500 else sales_data}\n\n"
            f"**财务域:**\n{finance_data[:500] if len(finance_data) > 500 else finance_data}"
        )
        print(f"[Analyzer+Reporter] 错误: {e}")

    print("[Analyzer+Reporter] 完成")
    return {
        "final_report": final_report,
        "_analysis": final_report,  # 兼容旧字段
        "run_logs": ["[Analyzer+Reporter] 分析报告已完成"],
    }
