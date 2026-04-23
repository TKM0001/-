"""
Decision-Dashboard 飞书集成模块

功能：
  - Token 管理（自动刷新 + 缓存）
  - 发送文本消息
  - 构建 & 发送互动卡片（Interactive Message Card）— 多区块结构化布局
"""

import re
import time
from datetime import datetime
from typing import Literal, Optional

import httpx

from .config import settings


# ============================================================
# 卡片构建辅助函数
# ============================================================

def _sanitize_for_feishu(text: str) -> str:
    """移除飞书不支持的字符（超出BMP平面的emoji等）"""
    # 移除码点 > 0xFFFF 的字符（代理对/非BMP字符）
    return ''.join(ch for ch in text if ord(ch) <= 0xFFFF)


def _md(text: str) -> dict:
    """Markdown 元素（支持飞书 Lark MD 语法）"""
    return {"tag": "markdown", "content": _sanitize_for_feishu(text)}


def _plain(text: str) -> dict:
    """纯文本元素"""
    return {"tag": "plain_text", "content": _sanitize_for_feishu(text)}


def _div() -> dict:
    """分割线（飞书用 hr）"""
    return {"tag": "hr"}


def _note(text: str) -> dict:
    """注释/辅助说明（灰色小字）"""
    return {"tag": "note", "elements": [{"tag": "plain_text", "content": text}]}


# ============================================================
# 报告解析器：将 Markdown 拆分为语义区块
# ============================================================

def _parse_report(report: str) -> tuple[list[str], str, str]:
    """
    解析 Markdown 报告，提取三个核心区块。

    Returns:
        (conclusions, detail_text, action_text)
        - conclusions: 核心结论行列表
        - detail_text:   详细分析原始文本
        - action_text:   行动建议原始文本
    """
    lines = report.split("\n")
    conclusions: list[str] = []
    detail_lines: list[str] = []
    action_lines: list[str] = []

    section = None  # conclusion | detail | action | None

    for line in lines:
        stripped = line.strip()

        # 章节标题检测
        heading_match = re.match(r'^#{1,4}\s+(.+)$', stripped)
        if heading_match:
            h = heading_match.group(1).lower()
            if any(k in h for k in ["核心结论", "一、"]):
                section = "conclusion"
                continue
            elif any(k in h for k in ["详细分析", "二、"]):
                section = "detail"
                continue
            elif any(k in h for k in ["风险", "行动", "四、", "五、"]):
                section = "action"
                continue
            else:
                section = None
                continue

        # 收集内容到对应区块
        if section == "conclusion":
            clean = stripped.lstrip("-*• ").strip()
            if clean and not clean.startswith("#"):
                conclusions.append(clean)
        elif section == "detail" and (stripped or detail_lines):
            detail_lines.append(line)
        elif section == "action" and (stripped or action_lines):
            action_lines.append(line)

    # 兜底：如果没识别出标准章节，用启发式拆分
    if not conclusions and not detail_lines:
        non_empty = [l.strip() for l in lines if l.strip() and not l.strip().startswith("#")]
        conclusions = non_empty[:5] if non_empty else ["报告生成完成"]
        detail_lines = lines

    return (
        conclusions,
        "\n".join(detail_lines).strip(),
        "\n".join(action_lines).strip(),
    )


def _highlight_numbers(text: str) -> str:
    """用加粗高亮关键指标（百分比/小数/大额金额），跳过年份和序号"""
    # 高亮百分比和小数（如 7.3%, 4.22, 25.3%）
    text = re.sub(r'(\d+\.\d+%?)', r'**\1**', text)
    # 高亮5位及以上整数（如销售额 23839），但排除年份 20xx
    text = re.sub(r'(?<![0-9])([2-9]\d{4,}|1\d{4,})(?![0-9])', r'**\1**', text)
    return text


def _truncate_table_to_list(md_text: str, max_chars: int = 1200) -> str:
    """将 Markdown 表格转换为列表格式（飞书卡片不支持标准表格语法）"""
    lines = md_text.split("\n")
    result: list[str] = []
    in_table = False
    headers: list[str] = []
    char_count = 0

    for line in lines:
        if char_count > max_chars:
            break

        is_table_row = line.strip().startswith("|") and "|" in line

        if is_table_row:
            # 跳过分隔行 |---|---|
            if re.match(r'^\s*\|?\s*[-:|]+\s*\|?\s*$', line.strip()):
                continue

            cells = [c.strip() for c in line.strip("|").split("|")]

            if not headers:
                headers = cells
                result.append(f"**{':'.join(headers)}**")
                char_count += len(result[-1])
            else:
                row_parts = []
                for i, cell in enumerate(cells):
                    label = headers[i] if i < len(headers) else f"列{i+1}"
                    if cell:
                        row_parts.append(f"{label}: {cell}")
                        char_count += len(cell)
                if row_parts:
                    result.append("- " + "；".join(row_parts))
                    char_count += sum(len(p) for p in row_parts)
        else:
            if in_table:
                result.append("")
                in_table = False
                headers = []
            result.append(line)
            char_count += len(line)

    if md_text.endswith("\n") and result and result[-1] != "":
        result.append("")
    return "\n".join(result)[:max_chars]


def _extract_markdown_tables(md_text: str) -> list[list[list[str]]]:
    """提取 Markdown 表格，返回 tables[row][cell] 结构"""
    lines = md_text.split("\n")
    tables: list[list[list[str]]] = []
    current: list[list[str]] = []

    for line in lines:
        stripped = line.strip()
        is_table_row = stripped.startswith("|") and "|" in stripped
        is_separator = bool(re.match(r'^\s*\|?\s*[-:|]+\s*\|?\s*$', stripped))

        if is_table_row:
            if is_separator:
                continue
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            current.append(cells)
        else:
            if len(current) >= 2:
                tables.append(current)
            current = []

    if len(current) >= 2:
        tables.append(current)

    return tables


def _render_table_as_markdown(table: list[list[str]], max_rows: int = 6) -> str:
    """将表格渲染为适合卡片展示的紧凑文本"""
    headers = table[0]
    rows = table[1:max_rows + 1]

    header_line = " | ".join(headers)
    rendered_rows = []
    for row in rows:
        cells = row + [""] * (len(headers) - len(row))
        rendered_rows.append(" | ".join(cells[:len(headers)]))

    result = [f"**{header_line}**"]
    result.extend(rendered_rows)

    if len(table) - 1 > max_rows:
        result.append(f"... 其余 {len(table) - 1 - max_rows} 行已省略")

    return "\n".join(result)


def _strip_markdown_tables(md_text: str) -> str:
    """移除 Markdown 表格，保留非表格正文"""
    lines = md_text.split("\n")
    kept: list[str] = []
    in_table = False

    for line in lines:
        stripped = line.strip()
        is_table_row = stripped.startswith("|") and "|" in stripped
        is_separator = bool(re.match(r'^\s*\|?\s*[-:|]+\s*\|?\s*$', stripped))

        if is_table_row or is_separator:
            in_table = True
            continue

        if in_table and not stripped:
            in_table = False
            continue

        kept.append(line)

    return "\n".join(kept).strip()


# ============================================================
# 主构建函数：多区块结构化卡片
# ============================================================

def build_result_card(report_text: str) -> dict:
    """构建更接近业务汇报风格的飞书结果卡片（单张，兼容旧接口）"""
    cards = build_result_cards_batch(report_text)
    return cards[0] if cards else build_error_card("报告为空")


# 飞书卡片内容上限（保守值，留余量）
_CARD_MAX_CHARS = 2500


def _build_single_card(title: str, template_color: str,
                        elements: list[dict], part_label: str = "") -> dict:
    """构建单张飞书卡片的通用函数"""
    header_title = f"{title}"
    if part_label:
        header_title += f"  {part_label}"

    all_elements: list[dict] = []
    if part_label:
        all_elements.append(_note(part_label))
    all_elements.extend(elements)

    ts = datetime.now().strftime("%H:%M")
    all_elements.extend([_div(), _note(f"Decision-Dashboard v0.1 | {ts}")])

    return {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {"tag": "plain_text", "content": _sanitize_for_feishu(header_title)},
                "template": template_color,
            },
            "elements": all_elements,
        },
    }


def build_result_cards_batch(report_text: str) -> list[dict]:
    """
    将报告拆分为多张飞书卡片，避免单条消息容量不足。

    拆分策略：
      卡片 1/ N: 核心结论 + 数据概览（摘要卡，蓝色）
      卡片 2/ N: 详细分析（详情卡，蓝色）
      卡片 3/ N: 风险与行动建议（行动卡，绿色）
    每张卡片内容控制在 _CARD_MAX_CHARS 以内。
    """
    conclusions, detail_text, action_text = _parse_report(report_text)
    tables = _extract_markdown_tables(report_text)

    # ---- 卡片1: 核心摘要 ----
    summary_elements: list[dict] = []

    if conclusions:
        summary_elements.append(_md(f"> **{ _highlight_numbers(conclusions[0]) }**"))
        summary_elements.append(_div())
        for idx, line in enumerate(conclusions[1:7], start=1):
            summary_elements.append(_md(f"{idx}. {_highlight_numbers(line)}"))

    # 数据概览表格（取第一张）
    if tables:
        table_md = _render_table_as_markdown(tables[0], max_rows=5)
        summary_elements.extend([_div(), _md("**关键数据**"), _md(table_md)])

    card1 = _build_single_card(
        title="经营决策分析 - 核心摘要",
        template_color="blue",
        elements=summary_elements,
        part_label=f"共 2-3 条消息",
    )
    cards = [card1]

    # ---- 卡片2: 详细分析（如果内容够长）----
    cleaned_detail = _strip_markdown_tables(detail_text).strip()
    if cleaned_detail:
        detail_elements: list[dict] = []
        # 按 _CARD_MAX_CHARS 分段
        remaining = cleaned_detail
        chunk_idx = 1
        while remaining:
            chunk = remaining[:_CARD_MAX_CHARS]
            remaining = remaining[_CARD_MAX_CHARS:]
            
            detail_chunk_elements = [_md(chunk)]
            if len(remaining) > 0:
                detail_chunk_elements.append(_md("\n*(续下条)*"))
            
            total_parts = 2 + (len(action_text.strip()) > 0) + \
                          ((len(cleaned_detail) + _CARD_MAX_CHARS - 1) // _CARD_MAX_CHARS - 1)
            
            card_detail = _build_single_card(
                title="经营决策分析 - 详细分析",
                template_color="blue",
                elements=detail_chunk_elements,
                part_label=f"{chunk_idx + 1}/{total_parts}" if total_parts > 2 else "",
            )
            cards.append(card_detail)
            chunk_idx += 1

    # ---- 卡片3: 行动建议 ----
    cleaned_action = _strip_markdown_tables(action_text).strip()
    if cleaned_action:
        action_elements: list[dict] = []
        remaining_action = cleaned_action
        while remaining_action:
            chunk = remaining_action[:_CARD_MAX_CHARS]
            remaining_action = remaining_action[_CARD_MAX_CHARS:]
            action_elements.append(_md(chunk))
        
        total_cards = len(cards) + 1
        card_action = _build_single_card(
            title="经营决策分析 - 行动建议",
            template_color="green",
            elements=action_elements,
            part_label=f"{total_cards}/{total_cards}",
        )
        cards.append(card_action)

    return cards if cards else [build_error_card("报告为空")]


def build_error_card(error_msg: str) -> dict:
    """构建错误提示卡片（红色模板）"""
    return {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {"tag": "plain_text", "content": "⚠️ 分析过程出现异常"},
                "template": "red",
            },
            "elements": [
                _md(f"**错误信息：**"),
                _md(f"```\n{error_msg[:500]}\n```"),
                _note("请稍后重试或联系管理员"),
            ],
        },
    }


def build_processing_card(message: str = "经营决策智脑正在跨域拉取数据，请稍候...") -> dict:
    """构建处理中提示卡片（蓝色模板）"""
    return {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {"tag": "plain_text", "content": "经营决策分析中"},
                "template": "blue",
            },
            "elements": [
                _md(f"**{_sanitize_for_feishu(message)}**"),
                _note("已收到你的问题，系统正在异步生成分析结果"),
            ],
        },
    }


# ============================================================
# 向后兼容的数据类（保留但不推荐使用）
# ============================================================

class FeishuCardHeader:
    """兼容旧接口"""
    def __init__(self, title: str, template: str = "blue"):
        self.title = title
        self.template = template

    def to_dict(self) -> dict:
        return {
            "title": {"tag": "plain_text", "content": self.title},
            "template": self.template,
        }


class FeishuInteractiveCard:
    """兼容旧接口"""
    def __init__(self, header=None, markdown_content=""):
        self.header = header
        self.markdown_content = markdown_content

    def to_dict(self) -> dict:
        if isinstance(self.header, FeishuCardHeader):
            return build_result_card(self.markdown_content)
        return self


# ============================================================
# 飞书 API 客户端
# ============================================================

class FeishuClient:
    """
    飞书 Bot API 封装

    功能：
      - tenant_access_token 自动管理
      - 发送文本消息
      - 发送互动卡片
    """

    TOKEN_URL = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
    SEND_MSG_URL = "https://open.feishu.cn/open-apis/im/v1/messages"

    def __init__(self):
        self._token: Optional[str] = None
        self._token_expire_at: float = 0.0

    async def _get_token(self) -> str:
        """获取或复用缓存的 tenant_access_token"""
        if self._token and time.time() < self._token_expire_at:
            return self._token

        async with httpx.AsyncClient() as client:
            resp = await client.post(
                self.TOKEN_URL,
                json={
                    "app_id": settings.feishu.app_id,
                    "app_secret": settings.feishu.app_secret,
                },
            )
            resp.raise_for_status()
            data = resp.json()

        if data.get("code") != 0:
            raise RuntimeError(f"飞书Token获取失败: {data}")

        self._token = data["tenant_access_token"]
        self._token_expire_at = time.time() + data.get("expire", 7200) - 60
        return self._token

    async def send_text(self, text: str, chat_id: Optional[str] = None) -> dict:
        """发送纯文本消息"""
        import json as _json

        if settings.feishu.webhook_url and not chat_id:
            async with httpx.AsyncClient() as client:
                resp = await client.post(
                    settings.feishu.webhook_url,
                    json={"msg_type": "text", "content": {"text": text}},
                )
                return resp.json()

        token = await self._get_token()
        headers = {"Authorization": f"Bearer {token}"}

        receive_id_type = "open_id"
        if chat_id and chat_id.startswith("oc_"):
            receive_id_type = "chat_id"
        elif chat_id and chat_id.startswith("ou_"):
            receive_id_type = "open_id"

        payload = {
            "receive_id": chat_id or "",
            "msg_type": "text",
            "content": _json.dumps({"text": text}),
        }
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                self.SEND_MSG_URL,
                headers=headers,
                json=payload,
                params={"receive_id_type": receive_id_type}
            )
            resp.raise_for_status()
            return resp.json()

    async def send_card(self, card, chat_id: Optional[str] = None) -> dict:
        """发送互动卡片消息（支持 dict 或 FeishuInteractiveCard）"""
        import json as _json

        # 兼容旧接口：如果传入的是 FeishuInteractiveCard 实例
        if hasattr(card, 'to_dict') and isinstance(card.to_dict(), dict):
            card_dict = card.to_dict()
        else:
            card_dict = card

        if settings.feishu.webhook_url and not chat_id:
            async with httpx.AsyncClient() as client:
                resp = await client.post(settings.feishu.webhook_url, json=card_dict)
                return resp.json()

        token = await self._get_token()
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

        receive_id_type = "open_id"
        if chat_id and chat_id.startswith("oc_"):
            receive_id_type = "chat_id"
        elif chat_id and chat_id.startswith("ou_"):
            receive_id_type = "open_id"

        payload = {
            "receive_id": chat_id or "",
            "msg_type": "interactive",
            "content": _json.dumps(card_dict.get("card", card_dict)),
        }
        
        # DEBUG: 记录实际发送的payload（临时调试）
        DEBUG_PATH = r"d:\code_buddy\_live_debug"
        try:
            import os as _os
            _os.makedirs(DEBUG_PATH, exist_ok=True)
            with open(_os.path.join(DEBUG_PATH, "_live_payload.json"), "w", encoding="utf-8") as df:
                _json.dump(payload, df, ensure_ascii=False, indent=2)
            with open(_os.path.join(DEBUG_PATH, "_live_card_raw.json"), "w", encoding="utf-8") as df:
                _json.dump(card_dict, df, ensure_ascii=False, indent=2)
        except Exception as debug_e:
            pass
        
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                self.SEND_MSG_URL,
                headers=headers,
                json=payload,
                params={"receive_id_type": receive_id_type}
            )
            
            # DEBUG: 记录API响应
            try:
                import os as _os
                _os.makedirs(DEBUG_PATH, exist_ok=True)
                with open(_os.path.join(DEBUG_PATH, "_live_response.json"), "w", encoding="utf-8") as df:
                    df.write(resp.text)
            except Exception:
                pass
            
            resp.raise_for_status()
            return resp.json()


# 全局单例
feishu_client = FeishuClient()
