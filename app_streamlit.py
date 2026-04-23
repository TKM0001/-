# pyright: reportMissingImports=none
"""
经营决策智能分析 v7.0（UI增强版）
================================

基于后端 LangGraph 多智能体工作流的前端界面：
  后端服务（7个节点）：router → cs/sales/finance_agent → simple/analyzer → reporter
  三域数据底座（9张表）：CS(3) + Sales(2) + Finance(3)
  UI增强：streamlit-extras 组件库（卡片/徽章/指标）

布局：纯居中单栏 — 标题 → 域卡片 → 输入框 → 快捷问题 → 报告卡片

用法: streamlit run app_streamlit.py --server.port 8502
"""

from datetime import datetime

import pymysql
import streamlit as st

from app.agent import compiled_graph
from app.config import settings


# ============================================================
# 常量定义
# ============================================================

DOMAINS = {
    "CS":      {"icon": "🎧", "cls": "cs",   "db": "cs",
                "tables": [("cs_feedback", "反馈"), ("cs_ticket", "工单"), ("cs_claim", "理赔")]},
    "Sales":   {"icon": "📦", "cls": "sales","db": "sales",
                "tables": [("sales_order", "订单"), ("sales_daily_gmv", "日GMV")]},
    "Finance": {"icon": "💰", "cls": "fin",  "db": "finance",
                "tables": [("finance_revenue", "营收"), ("finance_cost", "成本"), ("finance_profit", "利润")]},
}

QUICK_QUERIES = [
    ("⚡", "Q3 总销售额是多少？"),
    ("📊", "Q3 理赔金额是否有异常？"),
    ("🔗", "客户满意度对销售的影响？"),
    ("📈", "列出利润表所有数据"),
]

ACTION_BUTTONS = [
    ("📋 复制报告", False),
    ("🔄 重分析", False),
    ("🗑 清空结果", False),
]


# ============================================================
# 页面配置 & 全局 CSS
# ============================================================

st.set_page_config(
    page_title="经营决策智能分析",
    page_icon="🎯",
    layout="wide",
    initial_sidebar_state="collapsed",
)

st.markdown("""
<style>
/* ===== 隐藏侧边栏/菜单 ===== */
[data-testid="stSidebar"] { display: none !important; }
#MainMenu, header, footer { visibility: hidden !important; }

/* ===== 全局容器 ===== */
.main-container { max-width: 800px; margin: 32px auto 60px; padding: 0 20px; }

/* ===== 标题区 ===== */
.page-title {
    text-align: center; font-size: 26px; font-weight: 800;
    color: #0f172a; margin-bottom: 4px; letter-spacing: -0.03em;
}
.page-subtitle {
    text-align: center; color: #64748b;
    font-size: 13px; margin-bottom: 24px;
}

/* ===== 域状态卡片组 ===== */
.domain-cards {
    display: grid; grid-template-columns: repeat(3, 1fr);
    gap: 12px; margin-bottom: 24px;
}
.domain-card {
    background: #fff; border: 1px solid #e2e8f0;
    border-radius: 14px; padding: 16px;
    transition: box-shadow 0.2s;
}
.domain-card:hover { box-shadow: 0 4px 16px rgba(0,0,0,0.06); }
.dc-header { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; }
.dc-icon {
    width: 36px; height: 36px; border-radius: 10px;
    display: flex; align-items: center; justify-content: center;
    font-size: 17px;
}
.dc-icon.cs    { background: linear-gradient(135deg, #dbeafe, #eff6ff); }
.dc-icon.sales { background: linear-gradient(135deg, #dcfce7, #f0fdf4); }
.dc-icon.fin   { background: linear-gradient(135deg, #fef9c3, #fefce8); }
.dc-name { font-size: 13.5px; font-weight: 700; color: #334155; }
.dc-status-dot {
    width: 8px; height: 8px; border-radius: 50%;
    margin-left: auto; flex-shrink: 0;
}
.dot-ok  { background: #22c55e; box-shadow: 0 0 6px rgba(34,197,94,0.4); }
.dot-err { background: #ef4444; box-shadow: 0 0 6px rgba(239,68,68,0.4); }
.dc-tables { display: flex; flex-wrap: wrap; gap: 5px; margin-bottom: 10px; }
.dc-table-tag {
    font-size: 11px; color: #64748b; background: #f8fafc;
    padding: 3px 8px; border-radius: 6px; border: 1px solid #f1f5f9;
}
.dc-count { font-size: 20px; font-weight: 800; color: #0f172a; }
.dc-count-label { font-size: 11px; color: #94a3b8; }

/* ===== 输入框区域 ===== */
.input-area {
    background: #fff; border: 1.5px solid #e2e8f0;
    border-radius: 18px; box-shadow: 0 2px 12px rgba(0,0,0,0.04);
    padding: 6px; transition: all 0.2s;
}
.input-area:focus-within {
    border-color: #93c5fd;
    box-shadow: 0 2px 24px rgba(59,130,246,0.12);
}
[data-testid="stTextInput"] > div > div > input {
    background: transparent !important; border: none !important;
    font-size: 15px; color: #0f172a; line-height: 1.5; padding: 12px 8px;
}
[data-testid="stTextInput"] > div > div > input::placeholder { color: #cbd5e1; }
[data-testid="stTextInput"] > div > div > input:focus,
[data-testid="stTextInput"] > div { outline: none !important; border: none !important; box-shadow: none !important; }

/* ===== 按钮 ===== */
.stButton > button[kind="primary"] {
    background: linear-gradient(135deg, #2563eb, #3b82f6) !important;
    border: none !important; border-radius: 11px !important;
    width: 44px !important; height: 44px !important;
    font-size: 19px !important; color: #fff !important;
    box-shadow: 0 3px 12px rgba(37,99,235,0.28) !important;
    padding: 0 !important; flex-shrink: 0;
}
.stButton > button[kind="primary"]:hover { transform: scale(1.07) !important; }
.stButton > button:not([kind="primary"]) {
    background: #f8fafc !important; border: 1px solid #e2e8f0 !important;
    border-radius: 20px !important; font-size: 12.5px !important;
    color: #475569 !important; padding: 7px 16px !important;
    white-space: nowrap !important; font-weight: 500 !important;
}
.stButton > button:not([kind="primary"]):hover {
    border-color: #93c5fd !important; color: #1d4ed8 !important;
    background: #eff6ff !important;
}

/* ===== 报告卡片 ===== */
.report-card {
    background: #fff; border: 1px solid #e2e8f0;
    border-radius: 18px; box-shadow: 0 2px 16px rgba(0,0,0,0.05);
    padding: 28px; margin-top: 20px;
}
.rc-header {
    display: flex; justify-content: space-between;
    align-items: center; margin-bottom: 16px;
}
.rc-badge {
    display: inline-flex; align-items: center; gap: 5px;
    padding: 4px 13px; border-radius: 8px;
    font-size: 11.5px; font-weight: 700;
}
.badge-fast { background: #dcfce7; color: #15803d; }
.badge-full { background: #dbeafe; color: #1d4ed8; }
.rc-time { font-size: 12px; color: #94a3b8; }
.question-bar {
    background: #eff6ff; border-left: 3.5px solid #3b82f6;
    padding: 10px 16px; border-radius: 8px;
    font-size: 14.5px; font-weight: 600; color: #1e40af;
    margin-bottom: 18px;
}
.report-content {
    color: #1e293b; font-size: 14.5px; line-height: 1.85;
}
/* 报告标题 */
.rpt-title {
    font-size: 24px; font-weight: 800; color: #0f172a;
    margin-bottom: 20px; padding: 14px 18px;
    background: linear-gradient(135deg, #f8fafc, #f1f5f9);
    border-left: 5px solid #3b82f6;
    border-radius: 10px;
    line-height: 1.4;
    box-shadow: 0 2px 8px rgba(0,0,0,0.04);
}
/* 核心结论高亮框 */
.rpt-conclusion {
    background: linear-gradient(135deg, #fef3c7, #fde68a);
    border-left: 5px solid #f59e0b;
    padding: 16px 18px; margin: 18px 0;
    border-radius: 10px;
    box-shadow: 0 2px 12px rgba(245,158,11,0.15);
}
.rpt-conclusion strong {
    color: #92400e; font-size: 16px;
}
/* 章节标题 */
.rpt-section {
    font-size: 17px; font-weight: 700; color: #1e40af;
    margin: 24px 0 12px; padding: 8px 14px;
    background: linear-gradient(135deg, #eff6ff, #dbeafe);
    border-left: 4px solid #2563eb;
    border-radius: 8px;
    display: block;
    box-shadow: 0 1px 4px rgba(37,99,235,0.1);
}
.rpt-section::before { content: "▎ "; color: #3b82f6; font-weight: 800; }
/* 正文段落 */
.rpt-para { margin: 10px 0; text-align: justify; }
.rpt-body > p:first-child { margin-top: 0; }
/* 重点内容高亮 */
.rpt-highlight {
    background: linear-gradient(135deg, #dbeafe, #bfdbfe);
    padding: 12px 16px; border-radius: 8px;
    margin: 12px 0; border-left: 4px solid #2563eb;
    font-weight: 600; color: #1e3a8a;
    box-shadow: 0 2px 6px rgba(37,99,235,0.12);
}
/* 警告/风险提示 */
.rpt-warning {
    background: linear-gradient(135deg, #fee2e2, #fecaca);
    border-left: 4px solid #ef4444;
    padding: 12px 16px; border-radius: 8px;
    margin: 12px 0; color: #991b1b;
    font-weight: 600;
    box-shadow: 0 2px 6px rgba(239,68,68,0.15);
}
/* 成功/积极信息 */
.rpt-success {
    background: linear-gradient(135deg, #dcfce7, #bbf7d0);
    border-left: 4px solid #22c55e;
    padding: 12px 16px; border-radius: 8px;
    margin: 12px 0; color: #166534;
    font-weight: 600;
    box-shadow: 0 2px 6px rgba(34,197,94,0.12);
}
/* 列表 */
.rpt-list {
    padding-left: 4px; margin: 14px 0;
    list-style: none;
}
.rpt-list li {
    position: relative; padding: 10px 14px 10px 30px;
    margin: 8px 0; border-radius: 8px;
    background: linear-gradient(135deg, #f8fafc, #f1f5f9);
    line-height: 1.7; font-size: 14px;
    border: 1px solid #e2e8f0;
    transition: all 0.2s;
}
.rpt-list li:hover {
    background: linear-gradient(135deg, #eff6ff, #dbeafe);
    border-color: #bfdbfe;
    transform: translateX(4px);
}
.rpt-list li::before {
    content: "➤"; position: absolute; left: 10px;
    color: #3b82f6; font-size: 11px; top: 11px;
    font-weight: 700;
}
/* 数字高亮 */
.rpt-num {
    color: #0369a1; font-weight: 800;
    font-family: "SF Mono", Consolas, monospace;
    padding: 2px 8px; border-radius: 4px;
    background: linear-gradient(135deg, #e0f2fe, #bae6fd);
    border: 1px solid #7dd3fc;
    font-size: 14.5px;
}
/* 代码/字段名 */
.rpt-code {
    background: linear-gradient(135deg, #eff6ff, #f0f9ff);
    color: #1d4ed8; padding: 3px 9px;
    border-radius: 5px; font-size: 12.5px;
    font-family: "SF Mono", Consolas, monospace;
    border: 1px solid #bfdbfe;
    font-weight: 600;
}
/* 加粗文本在列表中 */
.rpt-list li strong {
    color: #0f172a; font-weight: 800;
    background: linear-gradient(135deg, #fef3c7, #fde68a);
    padding: 1px 6px; border-radius: 3px;
}
/* 关键指标卡片 */
.rpt-metric-card {
    display: inline-block;
    background: linear-gradient(135deg, #f8fafc, #ffffff);
    border: 2px solid #e2e8f0;
    border-radius: 12px;
    padding: 14px 20px;
    margin: 8px 12px 8px 0;
    text-align: center;
    box-shadow: 0 2px 8px rgba(0,0,0,0.06);
}
.rpt-metric-value {
    font-size: 26px; font-weight: 800;
    color: #2563eb; display: block;
    line-height: 1.2;
}
.rpt-metric-label {
    font-size: 12px; color: #64748b;
    margin-top: 4px; display: block;
    font-weight: 500;
}
/* 趋势指示器 */
.rpt-trend-up {
    color: #16a34a; font-weight: 700;
    background: #dcfce7; padding: 2px 8px;
    border-radius: 4px; font-size: 13px;
}
.rpt-trend-down {
    color: #dc2626; font-weight: 700;
    background: #fee2e2; padding: 2px 8px;
    border-radius: 4px; font-size: 13px;
}
.rpt-trend-stable {
    color: #2563eb; font-weight: 700;
    background: #dbeafe; padding: 2px 8px;
    border-radius: 4px; font-size: 13px;
}
/* 关键客户/数据卡片 */
.rpt-data-card {
    background: linear-gradient(135deg, #ffffff, #f8fafc);
    border: 2px solid #3b82f6;
    border-radius: 12px;
    padding: 16px 20px;
    margin: 16px 0;
    box-shadow: 0 4px 12px rgba(59,130,246,0.15);
    position: relative;
    overflow: hidden;
}
.rpt-data-card::before {
    content: "";
    position: absolute;
    top: 0; left: 0;
    width: 6px; height: 100%;
    background: linear-gradient(180deg, #3b82f6, #2563eb);
}
.rpt-data-card-title {
    font-size: 13px; font-weight: 700;
    color: #64748b; text-transform: uppercase;
    letter-spacing: 0.05em; margin-bottom: 8px;
}
.rpt-data-card-value {
    font-size: 28px; font-weight: 800;
    color: #1e40af; line-height: 1.2;
    margin-bottom: 6px;
}
.rpt-data-card-desc {
    font-size: 13.5px; color: #475569;
    line-height: 1.6;
}
.rpt-data-card-highlight {
    background: linear-gradient(135deg, #fef3c7, #fde68a);
    padding: 8px 12px; border-radius: 8px;
    margin-top: 10px; border-left: 3px solid #f59e0b;
    font-weight: 600; color: #92400e;
    font-size: 13.5px;
}
/* 表格美化 */
.rpt-table {
    width: 100%; border-collapse: separate;
    border-spacing: 0; margin: 16px 0;
    font-size: 13.5px;
}
.rpt-table th {
    background: linear-gradient(135deg, #f8fafc, #f1f5f9);
    padding: 12px 14px; text-align: left;
    border-bottom: 2px solid #cbd5e1;
    color: #334155; font-weight: 700;
    text-transform: uppercase; font-size: 12px;
    letter-spacing: 0.03em;
}
.rpt-table td {
    padding: 11px 14px; border-bottom: 1px solid #e2e8f0;
    color: #1e293b;
}
.rpt-table tr:last-child td { border-bottom: none; }
.rpt-table tr:hover td {
    background: linear-gradient(135deg, #eff6ff, #dbeafe);
}
/* Markdown 表格自动美化 */
.report-content table {
    @extend .rpt-table;
}
/* 表格（如果报告含表格）*/
.report-content table {
    width: 100%; border-collapse: collapse;
    margin: 14px 0; font-size: 13px;
}
.report-content th {
    background: #f8fafc; padding: 9px 12px;
    text-align: left; border: 1px solid #e2e8f0;
    color: #334155; font-weight: 600;
}
.report-content td { padding: 9px 12px; border: 1px solid #e2e8f0; }
.rc-actions {
    display: flex; gap: 8px;
    margin-top: 20px; padding-top: 16px;
    border-top: 1px solid #f1f5f9; flex-wrap: wrap;
}
.rc-actions .stButton > button:not([kind="primary"]) {
    border-radius: 10px !important; font-size: 13px !important;
    padding: 8px 14px !important;
}

/* ===== 思考过程折叠 ===== */
.streamlit-expanderHeader {
    background: #f8fafc !important; color: #475569 !important;
    border: 1px solid #e2e8f0 !important;
    border-radius: 10px !important; font-size: 13px !important;
    margin-top: 16px;
}
.streamlit-expanderHeader svg { width: 14px !important; height: 14px !important; }
.streamlit-expanderContents {
    background: #ffffff !important; border: 1px solid #e2e8f0 !important;
    border-top: none !important; border-radius: 0 0 10px 10px !important;
}

/* ===== 空状态提示 =====/* 空状态提示 */
.empty-hint {
    text-align: center; color: #94a3b8;
    font-size: 13px; padding: 30px 0;
}

/* ===== Markdown 渲染支持 ===== */
/* Markdown 标题 */
.report-content h1, .report-content h2, .report-content h3, .report-content h4 {
    margin-top: 24px; margin-bottom: 16px;
    font-weight: 700; line-height: 1.4;
    color: #0f172a;
}
.report-content h1 { font-size: 26px; border-bottom: 2px solid #e2e8f0; padding-bottom: 10px; }
.report-content h2 { font-size: 22px; border-left: 4px solid #3b82f6; padding-left: 12px; background: linear-gradient(135deg, #eff6ff, #dbeafe); padding: 10px 14px; border-radius: 6px; }
.report-content h3 { font-size: 18px; color: #1e40af; }
.report-content h4 { font-size: 16px; }

/* Markdown 粗体 */
.report-content strong {
    color: #0f172a; font-weight: 700;
}

/* Markdown 列表 */
.report-content ul, .report-content ol {
    padding-left: 24px; margin: 12px 0;
}
.report-content li {
    margin: 6px 0; line-height: 1.7;
    color: #1e293b;
}
.report-content li::marker {
    color: #3b82f6;
}

/* Markdown 引用 */
.report-content blockquote {
    border-left: 4px solid #94a3b8;
    padding-left: 16px; margin: 16px 0;
    color: #64748b; font-style: italic;
    background: #f8fafc; padding: 12px 16px;
    border-radius: 6px;
}

/* Markdown 代码块 */
.report-content pre {
    background: #1e293b; color: #e2e8f0;
    padding: 16px; border-radius: 8px;
    overflow-x: auto; margin: 16px 0;
    font-family: "SF Mono", Consolas, monospace;
    font-size: 13px;
}
.report-content code {
    background: linear-gradient(135deg, #eff6ff, #f0f9ff);
    color: #1d4ed8; padding: 2px 8px;
    border-radius: 4px; font-size: 12.5px;
    font-family: "SF Mono", Consolas, monospace;
    border: 1px solid #bfdbfe;
}
.report-content pre code {
    background: transparent; color: inherit;
    padding: 0; border: none;
}

/* Markdown 表格 */
.report-content table {
    width: 100%; border-collapse: separate;
    border-spacing: 0; margin: 16px 0;
    font-size: 13.5px;
}
.report-content th {
    background: linear-gradient(135deg, #f8fafc, #f1f5f9);
    padding: 12px 14px; text-align: left;
    border-bottom: 2px solid #cbd5e1;
    color: #334155; font-weight: 700;
    text-transform: uppercase; font-size: 12px;
    letter-spacing: 0.03em;
}
.report-content td {
    padding: 11px 14px; border-bottom: 1px solid #e2e8f0;
    color: #1e293b;
}
.report-content tr:last-child td { border-bottom: none; }
.report-content tr:hover td {
    background: linear-gradient(135deg, #eff6ff, #dbeafe);
}

/* Markdown 分割线 */
.report-content hr {
    border: none; border-top: 2px solid #e2e8f0;
    margin: 24px 0;
}

/* Markdown 链接 */
.report-content a {
    color: #2563eb; text-decoration: none;
    border-bottom: 1px solid transparent;
    transition: border-color 0.2s;
}
.report-content a:hover {
    border-bottom-color: #2563eb;
}
</style>""", unsafe_allow_html=True)


# ============================================================
# 数据层
# ============================================================

def _get_mysql_conn(db_name: str):
    """创建 MySQL 连接"""
    cfg = settings.mysql
    return pymysql.connect(
        host=cfg.host, port=cfg.port, user=cfg.user, password=cfg.password,
        database=cfg.get_db_name(db_name), charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
    )


def get_domain_stats():
    """获取三域各表的数据统计"""
    result = {}
    for name, info in DOMAINS.items():
        tables_data = []
        total = 0
        try:
            with _get_mysql_conn(str(info["db"])) as conn:
                with conn.cursor() as cur:
                    for tbl_en, tbl_cn in info["tables"]:
                        cur.execute(f"SELECT COUNT(*) as cnt FROM `{tbl_en}`")
                        row = cur.fetchone()
                        cnt = row["cnt"] if row else 0
                        total += cnt
                        tables_data.append({"name": tbl_cn, "count": cnt})
            result[name] = {"icon": info["icon"], "tables": tables_data, "total": total}
        except Exception:
            pass

    # 查询失败的域显示默认值
    for name, info in DOMAINS.items():
        if name not in result:
            default_tables = [{"name": t[1], "count": 0} for t in info["tables"]]
            result[name] = {"icon": info["icon"], "tables": default_tables, "total": 0}

    return result


# ============================================================
# 渲染组件
# ============================================================

def render_domain_cards():
    """渲染三域数据底座状态卡片"""
    stats = get_domain_stats()

    st.markdown('<div class="domain-cards">', unsafe_allow_html=True)
    cols = st.columns([1, 1, 1])

    for col, name in zip(cols, DOMAINS):
        with col:
            info = stats.get(name)
            if not info:
                continue
            icon = info.get("icon", "")
            has_err = any(t["count"] == 0 for t in info["tables"])
            dot_class = "dot-err" if has_err else "dot-ok"
            table_tags = "".join(
                f'<span class="dc-table-tag">{t["name"]} <b>{t["count"]}</b></span>'
                for t in info["tables"]
            )
            st.html(f'''
<div class="domain-card">
    <div class="dc-header">
        <div class="dc-icon {DOMAINS[name]["cls"]}">{icon}</div>
        <span class="dc-name">{name} 域</span>
        <div class="dc-status-dot {dot_class}"></div>
    </div>
    <div class="dc-tables">{table_tags}</div>
    <div class="dc-count">{info["total"]:,}<br><span class="dc-count-label">总记录数</span></div>
</div>''')
    st.markdown('</div>', unsafe_allow_html=True)


def render_input_area(has_report: bool, default_q: str = "") -> str:
    """
    渲染输入框区域，返回用户输入的文本。
    has_report=True 时显示紧凑版（带清空按钮），False 时显示完整版（带快捷问题）
    """
    if not has_report:
        # ---- 欢迎态输入 ----
        st.markdown('<div class="input-area">', unsafe_allow_html=True)
        qcol, bcol = st.columns([1, 0.11])
        with qcol:
            query = st.text_input("query_input", value=default_q,
                                  placeholder="输入您的经营决策问题...",
                                  label_visibility="collapsed")
        with bcol:
            execute = st.button("➤", key="_send", use_container_width=True, type="primary")
        st.markdown('</div>', unsafe_allow_html=True)

        # ---- 快捷问题按钮 ----
        st.markdown('<div class="quick-tags">', unsafe_allow_html=True)
        qcols = st.columns(len(QUICK_QUERIES))
        for ccol, (icon, txt) in zip(qcols, QUICK_QUERIES):
            with ccol:
                if st.button(f"{icon} {txt}", key=f"q_{hash(txt)}", use_container_width=True):
                    st.session_state["pending_query"] = txt
                    st.rerun()
        st.markdown('</div>', unsafe_allow_html=True)
    else:
        # ---- 对话态紧凑输入 ----
        st.markdown('<div class="input-area" style="margin-bottom:18px;">', unsafe_allow_html=True)
        i2, b2, c2 = st.columns([1, 0.11, 0.35])
        with i2:
            query = st.text_input("query_followup", value="", placeholder="继续提问...",
                                  label_visibility="collapsed")
        with b2:
            execute = st.button("➤", key="_send2", use_container_width=True, type="primary")
        with c2:
            if st.button("🗑 清空", use_container_width=True, key="_clear"):
                history = st.session_state.get("query_history", [])
                for key in list(st.session_state.keys()):
                    if key != "query_history":
                        del st.session_state[key]
                st.session_state.query_history = history
                st.rerun()
        st.markdown('</div>', unsafe_allow_html=True)

        # 对话态下立即处理提交
        if execute and query.strip():
            run_analysis(query.strip())

    return query if has_report or execute else ""


def run_analysis(q: str):
    """执行 AI 分析并保存结果到 session_state"""
    # 记录历史
    if "query_history" not in st.session_state:
        st.session_state.query_history = []
    st.session_state.query_history.append({
        "query": q, "time": datetime.now().strftime("%m-%d %H:%M")
    })
    st.session_state.query_history = st.session_state.query_history[-50:]

    # 调用后端
    with st.spinner("🤖 AI 正在分析..."):
        try:
            state = compiled_graph.invoke({
                "query": q, "router_intent": [],
                "cs_sql": None, "sales_sql": None, "finance_sql": None,
                "cs_data": None, "sales_data": None, "finance_data": None,
                "cs_sql_error": None, "sales_sql_error": None, "finance_sql_error": None,
                "retry_count": 0, "analysis_json": None, "final_report": None,
                "run_logs": [], "_analysis": None, "query_complexity": "full",
            })

            st.session_state.last_logs = state.get("run_logs", [])
            st.session_state.last_report = state.get("final_report", "")
            st.session_state.last_query = q
            st.session_state.last_complexity = state.get("query_complexity", "?")
            st.session_state.last_state = {
                k: v for k, v in state.items() if not k.startswith("_")
            }
        except Exception as e:
            st.error(f"❌ 分析失败: {e}")


def _format_report(raw: str) -> str:
    """
    渲染后端 Markdown 报告（保留原始格式 + 增强样式）
    
    Reporter Node 已生成完整 Markdown，此处只做：
    1. 使用 st.markdown 直接渲染 Markdown
    2. 通过 CSS 美化显示效果
    3. 特殊元素增强（关键客户卡片等）
    """
    if not raw:
        return '<p style="color:#94a3b8;text-align:center;padding:20px">暂无报告</p>'

    import re

    text = raw
    
    # 增强关键客户数据（保留 Markdown，只添加特殊样式容器）
    # 检测如 "CUST43640 是唯一 order_count=2 客户"
    def enhance_customer_card(match):
        cust_id = match.group(1)
        full_text = match.group(0)
        return f'''
<div class="rpt-data-card">
    <div class="rpt-data-card-title">🎯 关键客户发现</div>
    <div class="rpt-data-card-value">{cust_id}</div>
    <div class="rpt-data-card-desc">{full_text}</div>
    <div class="rpt-data-card-highlight">✨ 该客户为高价值复购客户，建议重点关注和维护</div>
</div>'''
    
    text = re.sub(
        r'(CUST\d+)\s*是.*?(order_count[=>]\s*\d+|复购 | 唯一)',
        enhance_customer_card,
        text,
        flags=re.IGNORECASE
    )
    
    return text


def render_report_bubble():
    """渲染报告卡片（问题 + 报告内容 + 操作按钮 + 思考过程）"""
    rpt = st.session_state.last_report
    cx = st.session_state.get("last_complexity", "?")
    ql = st.session_state.get("last_query", "")

    is_fast = (cx == "simple")
    badge_cls = "badge-fast" if is_fast else "badge-full"
    badge_txt = "⚡ 快速查询" if is_fast else "📊 深度分析"

    # ---- 卡片外层 ----
    st.markdown(f'''<div class="report-card">
    <div class="rc-header">
        <span class="rc-badge {badge_cls}">{badge_txt}</span>
        <span class="rc-time">{datetime.now().strftime("%H:%M")}</span>
    </div>
    <div class="question-bar">⚡ {ql}</div>
    <div class="report-content">
    </div>''', unsafe_allow_html=True)

    # ---- 报告正文（直接渲染 Markdown）----
    formatted = _format_report(rpt)
    st.markdown(formatted)

    # 增强信息栏
    if cx != "?":
        st.caption(f"📊 分析类型: ", unsafe_allow_html=False)
        _lbl = ("快速查询", "#16a34a") if is_fast else ("深度分析", "#2563eb")
        st.html(
            f'<span style="background:{_lbl[1]};color:white;'
            f'padding:3px 12px;border-radius:6px;font-size:11px;'
            f'font-weight:600;">{_lbl[0]}</span>'
        )

    # ---- 操作按钮行（三个都是原生按钮）----
    st.markdown('</div><div class="rc-actions">', unsafe_allow_html=True)
    b1, b2, b3 = st.columns(3)

    with b1:
        if st.button("📋 复制报告", use_container_width=True, key="_btn_copy"):
            st.session_state["show_code"] = True

    with b2:
        if st.button("🔄 重分析", use_container_width=True, key="_btn_rerun"):
            if ql:
                run_analysis(ql)
                st.rerun()

    with b3:
        if st.button("🗑 清空结果", use_container_width=True, key="_btn_clear"):
            history = st.session_state.get("query_history", [])
            for k in list(st.session_state.keys()):
                if k != "query_history":
                    del st.session_state[k]
            st.session_state.query_history = history
            st.rerun()

    st.markdown('</div>', unsafe_allow_html=True)

    # 点击复制后显示代码块（Streamlit 自带复制功能）
    if st.session_state.get("show_code"):
        st.caption("📋 下方为报告原文，可选中复制：")
        st.code(rpt, language=None)
        st.button("✅ 关闭", key="_close_copy")

    # ---- 思考过程折叠（卡片内底部）----
    logs = st.session_state.get("last_logs", [])
    if logs:
        with st.expander("🤖 AI 思考过程", expanded=False):
            for entry in logs:
                if isinstance(entry, dict):
                    node = entry.get("node", entry.get("type", "?"))
                    msg = entry.get("msg", entry.get("message", ""))
                    st.write(f"**{node}** {msg}")
                else:
                    st.write(str(entry))


# ============================================================
# 主页面
# ============================================================

def render_main():
    # ---- 处理重分析/清空 URL 参数 ----
    p = st.query_params
    if p.get("rerun") == "1" and st.session_state.get("last_query"):
        run_analysis(st.session_state.last_query)
        st.query_params.clear()
        st.rerun()
    if p.get("clear") == "1":
        history = st.session_state.get("query_history", [])
        for key in list(st.session_state.keys()):
            if key != "query_history":
                del st.session_state[key]
        st.session_state.query_history = history
        st.query_params.clear()
        st.rerun()

    pending = st.session_state.pop("pending_query", None)
    default_q = st.session_state.get("last_query", "") or ""
    has_report = bool(st.session_state.get("last_report"))

    st.markdown('<div class="main-container">', unsafe_allow_html=True)

    # 标题
    st.markdown('<div class="page-title">🎯 经营决策智能分析</div>', unsafe_allow_html=True)
    st.markdown(
        '<div class="page-subtitle">LangGraph 多智能体工作流 | 三域数据底座 | AI 驱动决策</div>',
        unsafe_allow_html=True,
    )

    # 域状态卡片（带状态指示器）
    render_domain_cards()

    # 输入区域（优先使用 pending，其次用 last_query）
    input_default = pending or default_q
    query = render_input_area(has_report, input_default)

    # 快捷查询直接执行（在输入框之后渲染，spinner 不会跑到顶部）
    if pending and not has_report:
        st.session_state["last_query"] = pending
        run_analysis(pending)
        st.rerun()

    # 首次提交处理（欢迎态）
    if not has_report and query.strip():
        run_analysis(query.strip())
        st.rerun()

    # 报告展示
    if has_report:
        render_report_bubble()

    st.markdown('</div>', unsafe_allow_html=True)


# ============================================================
# 入口
# ============================================================
render_main()
