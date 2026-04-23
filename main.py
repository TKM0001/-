"""
Decision-Dashboard FastAPI 应用入口

提供飞书 Webhook 接收端点，
使用异步方式调用 LangGraph 编排引擎。
"""

import json
import logging
from pathlib import Path
from contextlib import asynccontextmanager
from typing import Optional
from collections import defaultdict

from fastapi import FastAPI, Request, BackgroundTasks
from fastapi.responses import JSONResponse

from app.agent import compiled_graph
from app.feishu import feishu_client, build_result_card, build_error_card, build_processing_card

# 日志配置
LOG_PATH = Path(r"d:\code_buddy\app.log")
LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOG_PATH, encoding="utf-8"),
    ],
    force=True,
)
logger = logging.getLogger(__name__)

# ---- 消息去重（防止飞书 webhook 重试/多事件导致重复执行）----
_seen_message_ids: set[str] = set()
import time as _time
_recent_queries: dict[str, float] = {}  # query_hash -> timestamp
_DEDUP_WINDOW_SEC = 120  # 相同内容 2 分钟内视为重复


# ============================================================
# 异步任务：执行 LangGraph 并推送结果
# ============================================================

async def _execute_and_reply(user_query: str, chat_id: Optional[str] = None):
    """
    后台异步执行 LangGraph 工作流并将结果推送到飞书

    使用 compiled_graph.ainvoke 进行非阻塞调用，
    同步数据库操作通过 asyncio.to_thread 包装。
    """
    try:
        logger.info(f"[后台任务] 开始执行, query={user_query[:40]}... chat_id={chat_id}")
        # 1. 发送中间态卡片
        await feishu_client.send_card(
            build_processing_card("经营决策智脑正在跨域拉取数据，请稍候..."),
            chat_id=chat_id,
        )
        logger.info("中间态卡片已发送")

        # 2. 初始化状态并执行 LangGraph（异步调用）
        initial_state = {
            "query": user_query,
            "router_intent": [],
            "cs_sql": None,
            "sales_sql": None,
            "finance_sql": None,
            "cs_data": None,
            "sales_data": None,
            "finance_data": None,
            "cs_sql_error": None,
            "sales_sql_error": None,
            "finance_sql_error": None,
            "retry_count": 0,
            "analysis_json": None,
            "final_report": None,
            "run_logs": [],
        }

        logger.info("开始执行 LangGraph ...")
        final_state = await compiled_graph.ainvoke(initial_state)
        logger.info("LangGraph 执行完成")

        # 3. 提取最终报告
        report = final_state.get("final_report", "未生成报告")
        logs = final_state.get("run_logs", [])

        logger.info(f"运行日志 ({len(logs)} 条):\n" + "\n".join(logs))

        # 4. 推送结果卡片（支持分批）
        from app.feishu import build_result_cards_batch
        cards = build_result_cards_batch(report)
        
        # DEBUG
        try:
            import json as _dj, os as _os
            _dbg = r"d:\code_buddy\_live_debug"
            _os.makedirs(_dbg, exist_ok=True)
            with open(_os.path.join(_dbg, "_live_report.txt"), "w", encoding="utf-8") as f:
                f.write(report)
            with open(_os.path.join(_dbg, "_live_result_card.json"), "w", encoding="utf-8") as f:
                _dj.dump(cards[0], f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        
        for i, card in enumerate(cards):
            try:
                await feishu_client.send_card(card, chat_id=chat_id)
                logger.info(f"结果卡片 [{i+1}/{len(cards)}] 已推送到飞书")
                if i < len(cards) - 1:
                    import asyncio as _ai
                    await _ai.sleep(0.5)
            except Exception as card_err:
                logger.error(f"第 {i+1} 张卡片发送失败: {card_err}")
        
        logger.info(f"全部 {len(cards)} 张卡片推送完成")

    except Exception as e:
        logger.error(f"后台任务执行失败: {e}", exc_info=True)
        try:
            error_card = build_error_card(str(e))
            await feishu_client.send_card(error_card, chat_id=chat_id)
        except Exception as inner_e:
            logger.error(f"错误通知也发送失败: {inner_e}")


# ============================================================
# FastAPI 应用生命周期
# ============================================================

@asynccontextmanager
async def lifespan(_app: FastAPI):
    """应用启动/关闭钩子"""
    logger.info("=" * 50)
    logger.info(" Decision-Dashboard 启动中...")
    logger.info("=" * 50)
    yield
    logger.info(" Decision-Dashboard 已关闭")


app = FastAPI(title="Decision-Dashboard", version="0.1.0", lifespan=lifespan)


# ============================================================
# Webhook 端点
# ============================================================

@app.post("/feishu/event")
async def feishu_event(request: Request, background_tasks: BackgroundTasks):
    """
    飞书事件推送接收端点

    处理逻辑：
      1. 解析请求体，检测 challenge 字段 → 原样返回（URL 验证）
      2. 正式用户消息 → 触发后台异步任务，立即返回 HTTP 200
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(content={"code": -1, "msg": "无效的请求体"}, status_code=400)

    logger.info(f"[收到飞书事件] schema={body.get('schema','')} header={str(body.get('header',{}))[:100]}")

    # DEBUG: 写入完整请求体
    try:
        _dbg = r"d:\code_buddy\_live_debug"
        import os as _os; _os.makedirs(_dbg, exist_ok=True)
        with open(_os.path.join(_dbg, f"_webhook_{_time.time():.0f}.json"), "w", encoding="utf-8") as _f:
            json.dump(body, _f, ensure_ascii=False, indent=2)
    except Exception:
        pass

    # ---- Challenge 验证（URL 注册回调）----
    challenge = body.get("challenge")
    if challenge:
        logger.info(f"Challenge 验证请求：{challenge}")
        return JSONResponse(content={"challenge": challenge})

    logger.info(f"[处理流程] 通过challenge检查，开始提取问题...")

    # ---- 提取用户问题 ----
    try:
        user_query = ""
        schema_ = body.get("schema", "")

        # 飞书 v2 事件格式
        if schema_ == "2.0":
            event = body.get("event", {})
            message = event.get("message", {})
            content = message.get("content", "")
            content_obj = json.loads(content)
            user_query = content_obj.get("text", "").strip()
        else:
            # 兜底：直接从 body 中提取
            user_query = body.get("text", body.get("query", ""))

        # 清理飞书提及标记（如 @_user_1）
        import re
        user_query = re.sub(r'@_user_\d+', '', user_query)
        user_query = re.sub(r'@_bot_\d+', '', user_query)
        user_query = user_query.strip()

        if not user_query:
            logger.info(f"[处理流程] user_query为空，忽略")
            return JSONResponse(content={"code": 0, "msg": "空消息，忽略"})

        logger.info(f"[处理流程] 提取到问题: {user_query[:50]}...")
    except Exception as ex:
        logger.error(f"[处理流程] 提取问题异常: {ex}", exc_info=True)
        return JSONResponse(content={"code": -1, "msg": f"解析失败: {ex}"}, status_code=500)

    # 提取聊天 ID（用于主动推送）
    chat_id = None
    if schema_ == "2.0":
        chat_id = body.get("event", {}).get("message", {}).get("chat_id")

    # ---- 消息去重（飞书会因超时重试，避免重复执行）----
    msg_id = None
    if schema_ == "2.0":
        msg_id = body.get("event", {}).get("message", {}).get("message_id")
    else:
        msg_id = body.get("message_id")

    if msg_id and msg_id in _seen_message_ids:
        logger.info(f"消息 {msg_id[:12]}... 已处理过，跳过")
        return JSONResponse(content={"code": 0, "msg": "重复消息，忽略"})
    if msg_id:
        _seen_message_ids.add(msg_id)
        # 防止内存泄漏：最多保留最近 500 条
        if len(_seen_message_ids) > 500:
            _seen_message_ids.clear()

    logger.info(f"[处理流程] 通过去重检查，准备触发后台任务")

    # ---- 内容级去重（同一问题短时间内多次事件推送）----
    try:
        import hashlib
        query_hash = hashlib.md5(user_query.encode()).hexdigest()
        now = _time.time()
        if query_hash in _recent_queries:
            elapsed = now - _recent_queries[query_hash]
            if elapsed < _DEDUP_WINDOW_SEC:
                logger.info(f"[内容去重] 问题「{user_query[:30]}...」{elapsed:.1f}s 内已处理过，跳过")
                return JSONResponse(content={"code": 0, "msg": "重复问题，忽略"})
        # 清理过期记录
        _recent_queries = {k: v for k, v in _recent_queries.items() if now - v < _DEDUP_WINDOW_SEC}
        _recent_queries[query_hash] = now
    except Exception as ex:
        logger.error(f"[内容去重] 异常(不影响主流程): {ex}")

    logger.info(f"用户问题：{user_query[:80]}...")

    # ---- 异步触发 LangGraph 执行 ----
    background_tasks.add_task(_execute_and_reply, user_query, chat_id)
    logger.info(f"[处理流程] 后台任务已添加，即将返回200")

    # ---- 立即返回 200（防止飞书超时重试）----
    return JSONResponse(content={"code": 0, "msg": "已接收，后台处理中"})
