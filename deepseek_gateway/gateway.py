# gateway.py
"""DeepSeek Cache Gateway - FastAPI HTTP 网关"""

import os
import time
import logging
import json
import threading
from collections import deque
from datetime import datetime
from typing import Optional, List, Dict, Any

import aiohttp
from fastapi import FastAPI, Request, Response, HTTPException
from fastapi.responses import StreamingResponse
from fastapi.middleware.cors import CORSMiddleware

from .reorder import reorder_messages, compute_cache_key

logger = logging.getLogger(__name__)


class MetricsStore:
    """线程安全的内存指标存储"""
    
    def __init__(self, max_recent: int = 50):
        self._lock = threading.Lock()
        self._recent: deque = deque(maxlen=max_recent)
        self.total_requests = 0
        self.success_requests = 0
        self.error_requests = 0
        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0
        self.total_cache_hit_tokens = 0
        self.total_time = 0.0
        self.start_time = time.time()
    
    def record(self, status: str, elapsed: float,
                prompt_tokens: int = 0, completion_tokens: int = 0,
                cache_hit_tokens: int = 0):
        with self._lock:
            self.total_requests += 1
            if status == "ok":
                self.success_requests += 1
            else:
                self.error_requests += 1
            self.total_prompt_tokens += prompt_tokens
            self.total_completion_tokens += completion_tokens
            self.total_cache_hit_tokens += cache_hit_tokens
            self.total_time += elapsed
            
            hit_rate = (cache_hit_tokens / prompt_tokens * 100) if prompt_tokens > 0 else 0
            
            self._recent.append({
                "timestamp": datetime.now().isoformat(),
                "time": round(elapsed, 2),
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "cache_hit_tokens": cache_hit_tokens,
                "hit_rate": round(hit_rate, 1),
                "status": status,
            })
    
    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            recent_list = list(self._recent)
            
            avg_hit = 0.0
            avg_t = 0.0
            if recent_list:
                avg_hit = sum(r["hit_rate"] for r in recent_list) / len(recent_list)
                avg_t = sum(r["time"] for r in recent_list) / len(recent_list)
            
            overall_rate = 0.0
            if self.total_prompt_tokens > 0:
                overall_rate = self.total_cache_hit_tokens / self.total_prompt_tokens * 100
            
            return {
                "total_requests": self.total_requests,
                "success_requests": self.success_requests,
                "error_requests": self.error_requests,
                "avg_response_time": round(avg_t, 2),
                "avg_cache_hit_rate": round(avg_hit, 1),
                "overall_cache_rate": round(overall_rate, 1),
                "total_prompt_tokens": self.total_prompt_tokens,
                "total_completion_tokens": self.total_completion_tokens,
                "total_cache_hit_tokens": self.total_cache_hit_tokens,
                "uptime_seconds": round(time.time() - self.start_time, 1),
                "recent_requests": list(recent_list),
            }


metrics_store = MetricsStore()


def _convert_agentscope_message_format(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    消息格式兼容层：智能检测并处理不同来源的消息格式
    
    核心原则：
    - QwenPaw 通过 OpenAI SDK 发送的请求已经是标准 OpenAI 格式，直接透传
    - 只有当检测到 AgentScope 原始格式时才做转换
    - 保留所有原始字段（tool_call_id, tool_calls, name 等）
    
    标准OpenAI格式（QwenPaw/OpenAI SDK 发出的）:
      {"role": "system/user/assistant/tool", "content": str|None|list, ...}
      {"role": "assistant", "content": ..., "tool_calls": [...]}
      {"role": "tool", "tool_call_id": "...", "content": ..., "name": "..."}
    
    AgentScope 原始格式（较少见，但可能出现在某些场景）:
      {"role": "...", "content": [{"type": "text", "text": "..."},
                                {"type": "tool_use", "id": "...", ...},
                                {"type": "tool_result", "id": "...", ...}]}
    """
    converted = []
    
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        
        # ===== 快速路径：已包含 OpenAI 特有字段 → 直接透传 =====
        if "tool_call_id" in msg or "tool_calls" in msg:
            converted.append(msg)
            continue
        
        role = msg.get("role", "")
        raw_content = msg.get("content")
        
        # content 是非列表类型（字符串/None）→ 标准格式，透传
        if not isinstance(raw_content, list):
            converted.append(msg)
            continue
        
        # content 是列表 → 可能需要转换（AgentScope block 格式或 OpenAI 多模态）
        # 检查是否为 AgentScope 特有的 block 类型
        has_agentscope_blocks = False
        for block in raw_content:
            if isinstance(block, dict) and block.get("type") in ("tool_use", "tool_result", "thinking"):
                has_agentscope_blocks = True
                break
        
        if not has_agentscope_blocks:
            # 是 OpenAI 多模态格式（如 image_url, input_audio 等），直接透传
            converted.append(msg)
            continue
        
        # ===== AgentScope block 格式转换 =====
        content_blocks = []
        tool_calls = []
        tool_result_msgs = []
        
        for block in raw_content:
            if not isinstance(block, dict):
                continue
            
            typ = block.get("type", "")
            
            if typ == "text":
                text_val = block.get("text", "")
                if text_val is not None:
                    content_blocks.append(text_val)
            
            elif typ == "thinking":
                continue
            
            elif typ == "tool_use":
                tc_id = block.get("id", "")
                tc_name = block.get("name", "")
                tc_input = block.get("input", {})
                
                if tc_id and tc_name:
                    tool_calls.append({
                        "id": tc_id,
                        "type": "function",
                        "function": {
                            "name": tc_name,
                            "arguments": json.dumps(tc_input, ensure_ascii=False),
                        },
                    })
            
            elif typ == "tool_result":
                tr_id = block.get("id", "")
                tr_name = block.get("name", "")
                tr_output = block.get("output", [])
                
                textual_output = ""
                if isinstance(tr_output, list):
                    texts = []
                    for item in tr_output:
                        if isinstance(item, dict) and item.get("type") == "text":
                            texts.append(item.get("text", ""))
                        elif isinstance(item, str):
                            texts.append(item)
                    textual_output = "\n".join(texts)
                elif isinstance(tr_output, str):
                    textual_output = tr_output
                
                if tr_id:
                    tool_result_msgs.append({
                        "role": "tool",
                        "tool_call_id": tr_id,
                        "content": textual_output,
                        "name": tr_name or None,
                    })
            
            elif typ in ("image", "audio"):
                content_blocks.append(f"[{typ} content omitted]")
        
        # 插入 tool 结果
        for tr_msg in tool_result_msgs:
            converted.append(tr_msg)
        
        # 构建当前消息，保留原始消息的其他字段
        new_msg: Dict[str, Any] = {"role": role}
        
        # 保留原始消息中的非内容字段（如 name）
        for k, v in msg.items():
            if k not in ("role", "content") and v is not None:
                new_msg[k] = v
        
        if content_blocks:
            new_msg["content"] = "\n".join(content_blocks)
        elif not tool_calls:
            new_msg["content"] = None
        
        if tool_calls:
            new_msg["tool_calls"] = tool_calls
            if not new_msg.get("content"):
                new_msg["content"] = ""
        
        if new_msg.get("content") or new_msg.get("tool_calls"):
            new_msg = {k: v for k, v in new_msg.items() if v is not None}
            converted.append(new_msg)
    
    return converted


def _log_request_body(body: Dict[str, Any]) -> None:
    """打印请求体的详细信息（用于调试）"""
    logger.info("=" * 80)
    logger.info("【入站请求详情】")
    logger.info(f"  Model: {body.get('model')}")
    logger.info(f"  Stream: {body.get('stream')}")
    logger.info(f"  Tools: {'有' if body.get('tools') else '无'}")
    
    messages = body.get("messages", [])
    logger.info(f"  Messages 数量: {len(messages)}")
    for i, msg in enumerate(messages):
        logger.info(f"  [{i}] Role: {msg.get('role')}")
        content_preview = str(msg.get('content', ''))[:100]
        logger.info(f"      Content (预览): {content_preview}")
        if isinstance(msg.get('content'), list):
            logger.info(f"      Content 类型: 列表 (长度 {len(msg['content'])})")
    logger.info("=" * 80)


app = FastAPI(
    title="DeepSeek Cache Gateway",
    description="L0/L1 缓存优化的 DeepSeek API 网关",
    version="0.3.0",
)

# CORS 支持
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 配置
DEEPSEEK_API_URL = os.environ.get(
    "DEEPSEEK_API_URL",
    "https://api.deepseek.com/v1/chat/completions"
)
API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
GATEWAY_PORT = int(os.environ.get("GATEWAY_PORT", "8080"))

# 监控采样率 (0.0 ~ 1.0)
MONITOR_SAMPLE_RATE = float(os.environ.get("MONITOR_SAMPLE_RATE", "0.1"))


@app.get("/health")
async def health():
    """健康检查端点"""
    return {
        "status": "ok",
        "service": "deepseek-cache-gateway",
        "version": "0.3.0"
    }


@app.get("/metrics")
async def metrics():
    """返回缓存统计指标（供监控面板使用）"""
    return metrics_store.snapshot()


@app.post("/v1/chat/completions")
async def proxy_chat_completions(request: Request):
    """
    代理 /v1/chat/completions 请求
    
    流程：
    1. 接收客户端请求
    2. 提取 messages 和 tools
    3. 转换格式（处理 AgentScope 自定义格式）
    4. 执行 L0/L1 重排
    5. 转发到 DeepSeek 官方 API
    6. 返回响应（支持流式和非流式）
    """
    start_time = time.time()

    try:
        body = await request.json()
    except Exception as e:
        logger.error(f"[Gateway] JSON 解析失败: {e}")
        raise HTTPException(status_code=400, detail=f"Invalid JSON: {e}")

    # 打印请求详情（调试用）
    _log_request_body(body)
    
    # 提取关键参数
    original_messages = body.get("messages", [])
    tools = body.get("tools")
    is_stream = body.get("stream", False)

    logger.info(
        f"[Gateway] 收到请求: msgs={len(original_messages)}, "
        f"tools={'yes' if tools else 'no'}, stream={is_stream}"
    )
    
    # 处理特殊情况：如果 body 中有 "input" 字段而没有 "messages"
    if not original_messages and "input" in body:
        logger.info("[Gateway] 检测到使用 'input' 而非 'messages' 字段，尝试转换")
        original_messages = body["input"]
        body["messages"] = original_messages
    
    # 转换消息格式（处理 AgentScope 自定义格式）
    converted_messages = _convert_agentscope_message_format(original_messages)

    # 计算缓存键（用于监控）
    cache_key = compute_cache_key(converted_messages, tools) if _should_sample() else None

    # 核心步骤：重排消息
    reordered_messages = reorder_messages(converted_messages, tools)
    body["messages"] = reordered_messages

    # 构建转发请求头
    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
    }

    # 创建独立的 ClientSession（不在 async with 中，避免生命周期问题）
    timeout = aiohttp.ClientTimeout(total=300, connect=30)
    session = aiohttp.ClientSession(timeout=timeout)
    
    try:
        resp = await session.post(
            DEEPSEEK_API_URL,
            json=body,
            headers=headers,
        )

        if resp.status != 200:
            error_body = await resp.text()
            logger.error(f"[Gateway] DeepSeek 返回错误 {resp.status}: {error_body[:500]}")
            await session.close()
            raise HTTPException(
                status_code=resp.status,
                detail=f"DeepSeek API error: {error_body[:500]}"
            )

        if is_stream:
            # ===== 流式响应 =====
            # 关键：不使用 async with，让 response 的生命周期由 StreamingResponse 管理
            generator = _stream_generator(resp, start_time, cache_key, session)
            return StreamingResponse(
                generator,
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",  # 禁用 nginx 缓冲
                    "X-Cache-Key": cache_key or "",
                }
            )
        else:
            # ===== 非流式响应 =====
            response_body = await resp.read()
            elapsed = time.time() - start_time
            
            await session.close()

            # 记录监控信息
            if cache_key:
                _log_response_metrics(response_body, elapsed, cache_key)

            return Response(
                content=response_body,
                status_code=resp.status,
                media_type="application/json",
                headers={
                    "X-Response-Time": f"{elapsed:.3f}s",
                    "X-Cache-Key": cache_key or "",
                }
            )

    except aiohttp.ClientError as e:
        await session.close()
        logger.error(f"[Gateway] 转发失败: {e}")
        raise HTTPException(
            status_code=502,
            detail=f"Upstream error: {str(e)}"
        )
    except HTTPException:
        await session.close()
        raise
    except Exception as e:
        await session.close()
        logger.error(f"[Gateway] 未知错误: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Internal error: {str(e)}"
        )


async def _stream_generator(response, start_time: float, cache_key: Optional[str], session):
    """
    流式响应生成器
    
    关键改进：
    - 接收 session 参数，确保在流结束后正确关闭连接
    - 使用 iter_any() 逐块转发，保持原始字节不变
    - 在 finally 中确保清理资源
    """
    buffer = ""
    try:
        async for chunk in response.content.iter_any():
            yield chunk
            buffer += chunk.decode("utf-8", errors="ignore")

        # 流正常结束时记录指标
        elapsed = time.time() - start_time
        if cache_key:
            _log_stream_metrics(buffer, elapsed, cache_key)
        logger.info(f"[Gateway] 流式响应正常结束: 耗时 {elapsed:.2f}s")

    except aiohttp.ClientError as e:
        logger.warning(f"[Gateway] 流式传输中断 (客户端可能断开): {e}")
    except Exception as e:
        logger.error(f"[Gateway] 流式传输错误: {e}", exc_info=True)
    finally:
        # 确保清理资源
        try:
            response.release()
        except:
            pass
        try:
            await session.close()
        except:
            pass
        logger.debug("[Gateway] 流式资源已释放")


def _should_sample() -> bool:
    """判断是否应该采样记录此请求"""
    import random
    return random.random() < MONITOR_SAMPLE_RATE


def _log_response_metrics(response_body: bytes, elapsed: float, cache_key: str):
    """记录非流式响应的监控指标"""
    try:
        data = json.loads(response_body)
        usage = data.get("usage", {})
        
        prompt_tokens = usage.get("prompt_tokens", 0)
        completion_tokens = usage.get("completion_tokens", 0)
        cache_hit_tokens = usage.get("prompt_cache_hit_tokens", 0)
        
        hit_rate = (cache_hit_tokens / prompt_tokens * 100) if prompt_tokens > 0 else 0
        
        logger.info(
            f"[Metrics] key={cache_key[:12]}... | "
            f"time={elapsed:.2f}s | "
            f"tokens={prompt_tokens}+{completion_tokens} | "
            f"cache_hit={cache_hit_tokens} ({hit_rate:.1f}%)"
        )
        
        metrics_store.record(
            status="ok",
            elapsed=elapsed,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cache_hit_tokens=cache_hit_tokens,
        )
    except Exception as e:
        logger.debug(f"[Metrics] 解析失败: {e}")


def _log_stream_metrics(buffer: str, elapsed: float, cache_key: str):
    """记录流式响应的监控指标"""
    try:
        lines = buffer.strip().split("\n")
        last_data = None
        for line in reversed(lines):
            if line.startswith("data: ") and line != "data: [DONE]":
                last_data = line[6:]
                break
        
        if last_data:
            data = json.loads(last_data)
            usage = data.get("usage", {})
            
            prompt_tokens = usage.get("prompt_tokens", 0)
            completion_tokens = usage.get("completion_tokens", 0)
            cache_hit_tokens = usage.get("prompt_cache_hit_tokens", 0)
            
            hit_rate = (cache_hit_tokens / prompt_tokens * 100) if prompt_tokens > 0 else 0
            
            logger.info(
                f"[Metrics-Stream] key={cache_key[:12]}... | "
                f"time={elapsed:.2f}s | "
                f"tokens={prompt_tokens}+{completion_tokens} | "
                f"cache_hit={cache_hit_tokens} ({hit_rate:.1f}%)"
            )
            
            metrics_store.record(
                status="ok",
                elapsed=elapsed,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cache_hit_tokens=cache_hit_tokens,
            )
    except Exception as e:
        logger.debug(f"[Metrics-Stream] 解析失败: {e}")


if __name__ == "__main__":
    import uvicorn
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    )
    uvicorn.run(app, host="0.0.0.0", port=GATEWAY_PORT)
