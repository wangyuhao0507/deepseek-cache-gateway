# gateway.py
"""DeepSeek Cache Gateway - FastAPI HTTP 网关"""

import os
import time
import logging
import json
import threading
import asyncio
from collections import deque
from datetime import datetime
from typing import Optional, List, Dict, Any

import aiohttp
from fastapi import FastAPI, Request, Response, HTTPException
from fastapi.responses import StreamingResponse
from fastapi.middleware.cors import CORSMiddleware

from .reorder import reorder_messages, compute_cache_key
from .config import GatewayConfig, load_config
from .router import RouterEngine, router_from_config
from .adapters import BaseAdapter, discover_adapters, get_adapter, list_adapters

logger = logging.getLogger(__name__)

# ── 全局配置 ────────────────────────────────────────────────
_global_config: Optional[GatewayConfig] = None
"""模块级全局配置，由 init_gateway() 设置，方便外部直接导入 app 时使用"""
_router_engine: Optional[RouterEngine] = None
"""智能路由引擎实例"""
_adapter_instances: Dict[str, BaseAdapter] = {}
"""已初始化的适配器实例 {名称: 实例}"""
_adapter_enabled: Dict[str, bool] = {}
"""运行时适配器开关状态 {名称: True/False}，可通过 API 动态切换"""


def init_gateway(config: GatewayConfig):
    """初始化网关全局状态（在 uvicorn 启动前调用）"""
    global _global_config, _router_engine
    _global_config = config

    # 初始化路由引擎
    router_cfg = {
        "enabled": config.router_enabled,
        "default_model": config.router_default_model,
        "fallback_on_cooldown": config.router_fallback_on_cooldown,
        "fallback_on_rate_limit": config.router_fallback_on_rate_limit,
        "models": config.router_models,
        "rules": config.router_rules,
    }
    _router_engine = router_from_config(router_cfg)
    if _router_engine.config.enabled:
        logger.info(
            f"[Router] 已启用 | 默认={config.router_default_model} | "
            f"{len(config.router_models)} 模型 | {len(config.router_rules)} 规则"
        )


def get_router() -> RouterEngine:
    assert _router_engine is not None, "路由引擎未初始化"
    return _router_engine


def get_config() -> GatewayConfig:
    assert _global_config is not None, "请先调用 init_gateway(config)"
    return _global_config


# ── 适配器初始化 ────────────────────────────────────────────
_ADAPTER_ENABLED_MAP = {
    "responses": "adapter_responses_enabled",
    "anthropic": "adapter_anthropic_enabled",
}


def init_adapters(app_instance):
    """发现并注册适配器路由"""
    global _adapter_instances, _adapter_enabled
    cfg = get_config()
    discover_adapters()

    for name in list_adapters():
        # 检查是否启用
        config_key = _ADAPTER_ENABLED_MAP.get(name)
        enabled = True
        if config_key:
            enabled = getattr(cfg, config_key, True)
        _adapter_enabled[name] = enabled

        if not enabled:
            logger.info(f"[Adapter] {name} 已禁用（配置），可通过 API 动态开启")
            continue

        adapter_cls = get_adapter(name)
        if not adapter_cls:
            continue

        try:
            instance = adapter_cls()
            _adapter_instances[name] = instance

            for method, path in instance.routes:
                _register_adapter_route(app_instance, method, path, instance)
                logger.info(f"[Adapter] 注册路由: {method} {path} → {name}")

            instance.on_startup(app_instance)
            logger.info(f"[Adapter] {name} 初始化完成")
        except Exception as e:
            logger.error(f"[Adapter] {name} 初始化失败: {e}", exc_info=True)


def _register_adapter_route(app, method: str, path: str, adapter: BaseAdapter):
    """为适配器注册 FastAPI 路由"""
    from fastapi import Request as FastAPIRequest

    async def endpoint(request: FastAPIRequest):
        return await _handle_adapter_request(request, adapter)

    endpoint.__name__ = f"adapter_{adapter.name}_{method.lower().replace('/', '_')}"
    endpoint.__qualname__ = endpoint.__name__

    if method.upper() == "POST":
        app.post(path)(endpoint)
    elif method.upper() == "GET":
        app.get(path)(endpoint)
    elif method.upper() == "PUT":
        app.put(path)(endpoint)
    elif method.upper() == "DELETE":
        app.delete(path)(endpoint)


async def _handle_adapter_request(request: Request, adapter: BaseAdapter):
    """
    通用适配器请求处理器。

    复用 gateway.py 中的核心管道：
    格式转换 → L0/L1 重排 → 转发 DeepSeek → 格式转回 → 记录指标
    """
    # 运行时禁用检查
    if not _adapter_enabled.get(adapter.name, True):
        raise HTTPException(status_code=404, detail=f"Adapter '{adapter.name}' is disabled")
    cfg = get_config()
    start_time = time.time()

    try:
        body = await request.json()
    except Exception as e:
        logger.error(f"[{adapter.name}] JSON 解析失败: {e}")
        raise HTTPException(status_code=400, detail=f"Invalid JSON: {e}")

    # ── 1. 请求格式转换 ──────────────────────────────────
    ds_body = adapter.to_deepseek_request(body)
    original_messages = ds_body.get("messages", [])
    tools = ds_body.get("tools")
    is_stream = ds_body.get("stream", False)

    logger.info(
        f"[{adapter.name}] 收到请求: msgs={len(original_messages)}, "
        f"tools={'yes' if tools else 'no'}, stream={is_stream}"
    )

    # ── 2. 智能路由 ──────────────────────────────────────
    router = get_router()
    target_model = router.route(ds_body)
    original_client_model = body.get("model", "")

    if target_model == "__blocked__":
        logger.warning(f"[{adapter.name}] 请求被路由规则阻止")
        raise HTTPException(status_code=403, detail="Request blocked by routing rule")

    # 确定目标 API 地址和 Key
    target_api_key = cfg.api_key
    target_api_url = cfg.api_url

    for m in router.config.models:
        if m.name == target_model:
            if m.api_key:
                target_api_key = m.api_key
            if m.api_url:
                target_api_url = m.api_url
            break

    ds_body["model"] = target_model
    logger.info(
        f"[{adapter.name}] {original_client_model or 'auto'} → {target_model}"
    )

    # ── 3. L0/L1 重排 ───────────────────────────────────
    cache_key = compute_cache_key(original_messages, tools) if _should_sample() else None
    reordered_messages = reorder_messages(original_messages, tools)
    ds_body["messages"] = reordered_messages

    # ── 4. 构建请求头并转发 ─────────────────────────────
    # 先让适配器转换请求头，再覆盖关键字段
    upstream_headers = adapter.to_deepseek_headers(dict(request.headers))
    upstream_headers["Authorization"] = f"Bearer {target_api_key}"
    upstream_headers["Content-Type"] = "application/json"

    timeout = aiohttp.ClientTimeout(total=300, connect=30)
    session = aiohttp.ClientSession(timeout=timeout)

    try:
        resp = await session.post(
            target_api_url,
            json=ds_body,
            headers=upstream_headers,
        )

        if resp.status != 200:
            error_body = await resp.text()
            logger.error(f"[{adapter.name}] {target_model} 返回错误 {resp.status}: {error_body[:200]}")
            router.report_failure(target_model)
            await session.close()

            # 返回适配器格式的错误
            err_resp = adapter.get_error_response(resp.status, error_body[:500])
            return Response(
                content=json.dumps(err_resp, ensure_ascii=False),
                status_code=resp.status,
                media_type="application/json",
            )

        # ── 5. 响应处理 ─────────────────────────────────
        if is_stream:
            # 流式：逐块转换
            adapter_state = {"has_started": False}
            generator = _adapter_stream_generator(
                resp, start_time, cache_key, session,
                target_model, router, adapter, body, adapter_state,
            )
            return StreamingResponse(
                generator,
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                    "X-Cache-Key": cache_key or "",
                    "X-Routed-Model": target_model,
                    "X-Adapter": adapter.name,
                }
            )
        else:
            # 非流式：读取完整响应 → 转换 → 返回
            response_body = await resp.read()
            elapsed = time.time() - start_time
            await session.close()

            router.report_success(target_model)

            deepseek_data = json.loads(response_body)
            external_data = adapter.to_external_response(deepseek_data, body)

            # 记录指标
            usage = deepseek_data.get("usage", {})
            prompt_tokens = usage.get("prompt_tokens", 0)
            completion_tokens = usage.get("completion_tokens", 0)
            cache_hit_tokens = usage.get("prompt_cache_hit_tokens", 0)

            metrics_store.record(
                status="ok",
                elapsed=elapsed,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cache_hit_tokens=cache_hit_tokens,
            )

            logger.info(
                f"[{adapter.name}] 完成: time={elapsed:.2f}s | "
                f"tokens={prompt_tokens}+{completion_tokens} | "
                f"cache_hit={cache_hit_tokens}"
            )

            return Response(
                content=json.dumps(external_data, ensure_ascii=False),
                status_code=200,
                media_type="application/json",
                headers={
                    "X-Response-Time": f"{elapsed:.3f}s",
                    "X-Cache-Key": cache_key or "",
                    "X-Routed-Model": target_model,
                    "X-Adapter": adapter.name,
                }
            )

    except aiohttp.ClientError as e:
        await session.close()
        router.report_failure(target_model)
        logger.error(f"[{adapter.name}] 转发失败 ({target_model}): {e}")
        err_resp = adapter.get_error_response(502, f"Upstream error: {str(e)}")
        return Response(
            content=json.dumps(err_resp, ensure_ascii=False),
            status_code=502,
            media_type="application/json",
        )
    except HTTPException:
        await session.close()
        raise
    except Exception as e:
        await session.close()
        router.report_failure(target_model)
        logger.error(f"[{adapter.name}] 未知错误: {e}", exc_info=True)
        err_resp = adapter.get_error_response(500, f"Internal error: {str(e)}")
        return Response(
            content=json.dumps(err_resp, ensure_ascii=False),
            status_code=500,
            media_type="application/json",
        )


async def _adapter_stream_generator(
    response, start_time: float, cache_key: Optional[str],
    session, model_name: str, router, adapter: BaseAdapter,
    original_body: dict, state: dict,
):
    """
    流式响应生成器：逐块读取 DeepSeek SSE → 转为目标格式 SSE。
    """
    buffer = ""
    full_text = ""
    try:
        async for raw_chunk in response.content.iter_any():
            chunk_str = raw_chunk.decode("utf-8", errors="replace")
            buffer += chunk_str
            full_text += chunk_str

            # 逐行解析 SSE
            lines = chunk_str.split("\n")
            for line in lines:
                if line.startswith("data: ") and line != "data: [DONE]":
                    try:
                        chunk_data = json.loads(line[6:])
                        external_event = adapter.to_external_stream_chunk(chunk_data, original_body)
                        if external_event:
                            yield (external_event + "\n").encode("utf-8")
                    except json.JSONDecodeError:
                        continue
                    except Exception as e:
                        logger.debug(f"[{adapter.name}] 流式转换错误: {e}")
                        continue

        elapsed = time.time() - start_time
        if router:
            router.report_success(model_name)

        # 从 buffer 中解析 usage
        try:
            for line in reversed(buffer.strip().split("\n")):
                if line.startswith("data: ") and line != "data: [DONE]":
                    last_data = json.loads(line[6:])
                    usage = last_data.get("usage", {})
                    if usage:
                        prompt_tokens = usage.get("prompt_tokens", 0)
                        completion_tokens = usage.get("completion_tokens", 0)
                        cache_hit_tokens = usage.get("prompt_cache_hit_tokens", 0)
                        metrics_store.record(
                            status="ok",
                            elapsed=elapsed,
                            prompt_tokens=prompt_tokens,
                            completion_tokens=completion_tokens,
                            cache_hit_tokens=cache_hit_tokens,
                        )
                        logger.info(
                            f"[{adapter.name}-Stream] 完成: time={elapsed:.2f}s | "
                            f"tokens={prompt_tokens}+{completion_tokens} | "
                            f"cache_hit={cache_hit_tokens}"
                        )
                        break
        except Exception:
            pass

        logger.info(f"[{adapter.name}] 流式响应正常结束: 耗时 {elapsed:.2f}s")

    except aiohttp.ClientError as e:
        if router:
            router.report_failure(model_name)
        logger.warning(f"[{adapter.name}] 流式传输中断: {e}")
    except Exception as e:
        if router:
            router.report_failure(model_name)
        logger.error(f"[{adapter.name}] 流式传输错误: {e}", exc_info=True)
    finally:
        try:
            response.release()
        except:
            pass
        try:
            await session.close()
        except:
            pass


# ── 指标存储 ────────────────────────────────────────────────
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


# ── 消息格式转换 ────────────────────────────────────────────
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
        has_agentscope_blocks = False
        for block in raw_content:
            if isinstance(block, dict) and block.get("type") in ("tool_use", "tool_result", "thinking"):
                has_agentscope_blocks = True
                break

        if not has_agentscope_blocks:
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

        for tr_msg in tool_result_msgs:
            converted.append(tr_msg)

        new_msg: Dict[str, Any] = {"role": role}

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


# ── 缓存预热引擎 ────────────────────────────────────────────
_warmup_task: Optional[asyncio.Task] = None


async def _warmup_single(session: aiohttp.ClientSession, cfg: GatewayConfig) -> bool:
    """发送一条预热请求到 DeepSeek"""
    warmup_messages = [
        {"role": "system", "content": cfg.warmup_system_prompt or "You are a helpful assistant."},
        {"role": "user", "content": "."},
    ]
    body = {
        "model": cfg.model,
        "messages": warmup_messages,
        "stream": False,
        "max_tokens": 1,
    }
    headers = {
        "Authorization": f"Bearer {cfg.api_key}",
        "Content-Type": "application/json",
    }
    try:
        resp = await session.post(cfg.api_url, json=body, headers=headers, timeout=aiohttp.ClientTimeout(total=60))
        if resp.status == 200:
            data = await resp.json()
            usage = data.get("usage", {})
            hit = usage.get("prompt_cache_hit_tokens", 0)
            total = usage.get("prompt_tokens", 0)
            logger.info(f"[预热] 缓存预热成功: prompt={total}, hit={hit}, rate={hit/max(total,1)*100:.1f}%")
            return True
        else:
            logger.warning(f"[预热] DeepSeek 返回 {resp.status}")
            return False
    except Exception as e:
        logger.debug(f"[预热] 请求失败: {e}")
        return False


async def warmup_cache():
    """执行一次缓存预热"""
    cfg = get_config()
    if not cfg.warmup_enabled or not cfg.api_key:
        return

    logger.info("[预热] 开始缓存预热...")
    async with aiohttp.ClientSession() as session:
        ok = await _warmup_single(session, cfg)
        if ok:
            logger.info("[预热] 缓存预热完成 ✅")
        else:
            logger.warning("[预热] 缓存预热失败（不影响网关正常工作）")


async def cache_keepalive_loop():
    """
    定时刷新缓存的后台任务。
    每 `warmup_interval` 秒发一次预热请求，防止缓存过期。
    """
    cfg = get_config()
    if not cfg.warmup_enabled or cfg.warmup_interval <= 0:
        return

    logger.info(f"[预热] 缓存保持激活: 每 {cfg.warmup_interval}s 刷新一次")
    async with aiohttp.ClientSession() as session:
        while True:
            await asyncio.sleep(cfg.warmup_interval)
            ok = await _warmup_single(session, cfg)
            if ok:
                logger.debug("[预热] 缓存保持激活成功")


# ── FastAPI 应用 ──────────────────────────────────────────
app = FastAPI(
    title="DeepSeek Cache Gateway",
    description="L0/L1 缓存优化的 DeepSeek API 网关",
    version="0.3.0",
)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def on_startup():
    """应用启动时：预热缓存 + 启动保持激活定时器"""
    global _global_config, _router_engine
    if _global_config is None:
        _global_config = load_config()
        logger.info("未调用 init_gateway()，已自动加载配置")

    # 如果路由引擎未初始化，自动初始化
    if _router_engine is None:
        router_cfg = {
            "enabled": _global_config.router_enabled,
            "default_model": _global_config.router_default_model,
            "fallback_on_cooldown": _global_config.router_fallback_on_cooldown,
            "fallback_on_rate_limit": _global_config.router_fallback_on_rate_limit,
            "models": _global_config.router_models,
            "rules": _global_config.router_rules,
        }
        _router_engine = router_from_config(router_cfg)
        if _router_engine and _router_engine.config.enabled:
            logger.info(f"[Router] 已自动初始化 | 默认={_global_config.router_default_model}")

    cfg = get_config()

    # 初始化适配器
    try:
        init_adapters(app)
    except Exception as e:
        logger.warning(f"[Adapter] 初始化异常: {e}")

    # 预热
    if cfg.warmup_enabled:
        await warmup_cache()
        # 定时刷新
        global _warmup_task
        _warmup_task = asyncio.create_task(cache_keepalive_loop())

    logger.info(f"Gateway 就绪 | port={cfg.port} | model={cfg.model} | warmup={'开' if cfg.warmup_enabled else '关'}")


@app.on_event("shutdown")
async def on_shutdown():
    global _warmup_task
    if _warmup_task:
        _warmup_task.cancel()
        _warmup_task = None


@app.get("/health")
async def health():
    """健康检查端点"""
    cfg = get_config()
    from . import __version__
    return {
        "status": "ok",
        "service": "deepseek-cache-gateway",
        "version": __version__,
        "model": cfg.model,
        "warmup": cfg.warmup_enabled,
    }


@app.get("/metrics")
async def metrics():
    """返回缓存统计指标（供监控面板使用）"""
    return metrics_store.snapshot()


@app.get("/router-status")
async def router_status():
    """返回路由引擎状态"""
    router = get_router()
    return {
        "enabled": router.config.enabled,
        "default_model": router.config.default_model,
        "cooldowns": router.active_cooldowns(),
        "models": [
            {
                "name": m.name,
                "tier": m.tier,
                "rpm_limit": m.rpm,
                "rpm_usage": router.rate_usage(m.name),
            }
            for m in router.config.models
        ],
        "rules": [
            {
                "name": r.name,
                "action": r.action,
                "route_to": r.route_to,
            }
            for r in router.config.rules
        ],
    }


@app.get("/adapter-status")
async def adapter_status():
    """返回已注册的适配器状态（含运行时开关状态）"""
    global _adapter_instances, _adapter_enabled
    return {
        "adapters": [
            {
                "name": name,
                "enabled": _adapter_enabled.get(name, True),
                "routes": inst.routes,
            }
            for name, inst in _adapter_instances.items()
        ]
    }


@app.post("/adapter/{name}/enable")
async def adapter_enable(name: str):
    """运行时开启某个适配器"""
    global _adapter_enabled
    if name not in _adapter_instances:
        raise HTTPException(status_code=404, detail=f"Adapter '{name}' not found")
    _adapter_enabled[name] = True
    logger.info(f"[Adapter] {name} 已通过 API 开启")
    return {"status": "ok", "adapter": name, "enabled": True}


@app.post("/adapter/{name}/disable")
async def adapter_disable(name: str):
    """运行时关闭某个适配器"""
    global _adapter_enabled
    if name not in _adapter_instances:
        raise HTTPException(status_code=404, detail=f"Adapter '{name}' not found")
    _adapter_enabled[name] = False
    logger.info(f"[Adapter] {name} 已通过 API 关闭")
    return {"status": "ok", "adapter": name, "enabled": False}


@app.get("/admin")
async def admin_page():
    """Web 管理页面"""
    global _adapter_instances, _adapter_enabled

    adapters_rows = ""
    for name, inst in _adapter_instances.items():
        enabled = _adapter_enabled.get(name, True)
        label = {"responses": "Codex (Responses API)", "anthropic": "Claude (Messages API)"}.get(name, name)
        routes_str = ", ".join(f"{m} {p}" for m, p in inst.routes)
        checked = "checked" if enabled else ""
        adapters_rows += f"""
        <div class="adapter-item {'disabled' if not enabled else ''}">
            <div class="adapter-info">
                <div class="adapter-name">{label}</div>
                <div class="adapter-routes">{routes_str}</div>
            </div>
            <label class="toggle">
                <input type="checkbox" class="adapter-toggle" data-adapter="{name}" {checked}>
                <span class="slider"></span>
            </label>
        </div>
        """

    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>DeepSeek Cache Gateway - Admin</title>
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
            background: #0d1117; color: #c9d1d9; min-height: 100vh;
            display: flex; flex-direction: column; align-items: center;
            padding: 40px 20px;
        }}
        .container {{ max-width: 680px; width: 100%; }}
        h1 {{
            font-size: 24px; font-weight: 600; margin-bottom: 8px;
            display: flex; align-items: center; gap: 12px;
        }}
        h1 span {{ color: #58a6ff; }}
        .subtitle {{ color: #8b949e; font-size: 14px; margin-bottom: 32px; }}
        .card {{
            background: #161b22; border: 1px solid #30363d;
            border-radius: 12px; padding: 24px; margin-bottom: 16px;
        }}
        .card-title {{
            font-size: 14px; font-weight: 600; color: #8b949e;
            text-transform: uppercase; letter-spacing: 0.5px; margin-bottom: 16px;
        }}
        .adapter-item {{
            display: flex; align-items: center; justify-content: space-between;
            padding: 16px 0; border-bottom: 1px solid #21262d;
        }}
        .adapter-item:last-child {{ border-bottom: none; padding-bottom: 0; }}
        .adapter-item:first-child {{ padding-top: 0; }}
        .adapter-item.disabled .adapter-name {{ color: #484f58; }}
        .adapter-item.disabled .adapter-routes {{ color: #30363d; }}
        .adapter-name {{ font-size: 16px; font-weight: 500; margin-bottom: 4px; }}
        .adapter-routes {{ font-size: 13px; color: #8b949e; font-family: monospace; }}
        .toggle {{ position: relative; display: inline-block; width: 48px; height: 26px; flex-shrink: 0; }}
        .toggle input {{ opacity: 0; width: 0; height: 0; }}
        .slider {{
            position: absolute; cursor: pointer; top: 0; left: 0; right: 0; bottom: 0;
            background: #21262d; border-radius: 26px; transition: .3s;
        }}
        .slider::before {{
            content: ""; position: absolute; height: 20px; width: 20px;
            left: 3px; bottom: 3px; background: #484f58; border-radius: 50%; transition: .3s;
        }}
        .toggle input:checked + .slider {{ background: #238636; }}
        .toggle input:checked + .slider::before {{ transform: translateX(22px); background: #fff; }}
        .stats-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }}
        .stat-item {{ text-align: center; padding: 12px; background: #0d1117; border-radius: 8px; }}
        .stat-value {{ font-size: 24px; font-weight: 600; color: #58a6ff; }}
        .stat-label {{ font-size: 12px; color: #8b949e; margin-top: 4px; }}
        .footer {{ text-align: center; color: #484f58; font-size: 12px; margin-top: 32px; }}
        .toast {{
            position: fixed; bottom: 24px; left: 50%; transform: translateX(-50%);
            background: #238636; color: #fff; padding: 12px 24px; border-radius: 8px;
            font-size: 14px; opacity: 0; transition: opacity .3s; pointer-events: none;
        }}
        .toast.show {{ opacity: 1; }}
    </style>
</head>
<body>
    <div class="container">
        <h1>
            <span>⚡</span> DeepSeek Cache Gateway
        </h1>
        <div class="subtitle">API 格式适配器管理 — 运行时开关，无需重启</div>

        <div class="card">
            <div class="card-title">🔌 适配器</div>
            {adapters_rows}
        </div>

        <div class="card">
            <div class="card-title">📊 快速状态</div>
            <div class="stats-grid">
                <div class="stat-item">
                    <div class="stat-value" id="stat-total">-</div>
                    <div class="stat-label">总请求</div>
                </div>
                <div class="stat-item">
                    <div class="stat-value" id="stat-rate">-</div>
                    <div class="stat-label">缓存命中率</div>
                </div>
            </div>
        </div>

        <div class="footer">
            DeepSeek Cache Gateway · 适配器状态实时生效
        </div>
    </div>

    <div class="toast" id="toast"></div>

    <script>
        // 适配器开关
        document.querySelectorAll('.adapter-toggle').forEach(toggle => {{
            toggle.addEventListener('change', async function() {{
                const name = this.dataset.adapter;
                const action = this.checked ? 'enable' : 'disable';
                try {{
                    const resp = await fetch('/adapter/' + name + '/' + action, {{ method: 'POST' }});
                    if (!resp.ok) throw new Error(await resp.text());
                    showToast(action === 'enable' ? '已开启 ' + name : '已关闭 ' + name);
                    // 更新样式
                    const item = this.closest('.adapter-item');
                    item.classList.toggle('disabled', !this.checked);
                }} catch (e) {{
                    this.checked = !this.checked; // 回滚
                    showToast('操作失败: ' + e.message, true);
                }}
            }});
        }});

        // 刷新统计
        async function refreshStats() {{
            try {{
                const resp = await fetch('/metrics');
                const data = await resp.json();
                document.getElementById('stat-total').textContent = data.total_requests || 0;
                document.getElementById('stat-rate').textContent = (data.overall_cache_rate || 0).toFixed(1) + '%';
            }} catch (e) {{}}
        }}
        refreshStats();
        setInterval(refreshStats, 5000);

        function showToast(msg, isError = false) {{
            const t = document.getElementById('toast');
            t.textContent = msg;
            t.style.background = isError ? '#da3633' : '#238636';
            t.classList.add('show');
            setTimeout(() => t.classList.remove('show'), 2000);
        }}
    </script>
</body>
</html>"""
    return Response(content=html, media_type="text/html")


@app.get("/v1/models")
async def list_models():
    """列出可用模型（兼容 OpenAI 客户端）"""
    cfg = get_config()
    return {
        "object": "list",
        "data": [
            {
                "id": cfg.model,
                "object": "model",
                "created": int(time.time()),
                "owned_by": "deepseek",
            }
        ]
    }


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
    cfg = get_config()
    start_time = time.time()

    try:
        body = await request.json()
    except Exception as e:
        logger.error(f"[Gateway] JSON 解析失败: {e}")
        raise HTTPException(status_code=400, detail=f"Invalid JSON: {e}")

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

    # ── 智能路由 ──────────────────────────────────────────
    router = get_router()
    target_model = router.route(body)
    original_client_model = body.get("model", "")

    if target_model == "__blocked__":
        logger.warning(f"[Gateway] 请求被路由规则阻止")
        raise HTTPException(status_code=403, detail="Request blocked by routing rule")

    # 确定最终请求参数（模型名、API Key、API URL）
    target_api_key = cfg.api_key
    target_api_url = cfg.api_url

    # 查找路由模型定义，看是否有独立的 api_key/api_url
    for m in router.config.models:
        if m.name == target_model:
            if m.api_key:
                target_api_key = m.api_key
            if m.api_url:
                target_api_url = m.api_url
            break

    body["model"] = target_model
    est_tokens = sum(len(str(m.get('content', ''))) for m in converted_messages)
    logger.info(
        f"[Router] {original_client_model or 'auto'} → {target_model} "
        f"(est_tokens={est_tokens})"
    )

    # 计算缓存键（用于监控）
    cache_key = compute_cache_key(converted_messages, tools) if _should_sample() else None

    # 核心步骤：重排消息
    reordered_messages = reorder_messages(converted_messages, tools)
    body["messages"] = reordered_messages

    # 构建转发请求头
    headers = {
        "Authorization": f"Bearer {target_api_key}",
        "Content-Type": "application/json",
    }

    # 创建独立 ClientSession
    timeout = aiohttp.ClientTimeout(total=300, connect=30)
    session = aiohttp.ClientSession(timeout=timeout)

    try:
        resp = await session.post(
            target_api_url,
            json=body,
            headers=headers,
        )

        if resp.status != 200:
            error_body = await resp.text()
            logger.error(f"[Gateway] {target_model} 返回错误 {resp.status}: {error_body[:200]}")
            router.report_failure(target_model)
            await session.close()
            raise HTTPException(
                status_code=resp.status,
                detail=f"{target_model} API error: {error_body[:500]}"
            )

        if is_stream:
            generator = _stream_generator(resp, start_time, cache_key, session, target_model, router)
            return StreamingResponse(
                generator,
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                    "X-Cache-Key": cache_key or "",
                    "X-Routed-Model": target_model,
                }
            )
        else:
            response_body = await resp.read()
            elapsed = time.time() - start_time
            await session.close()

            router.report_success(target_model)

            if cache_key:
                _log_response_metrics(response_body, elapsed, cache_key)

            return Response(
                content=response_body,
                status_code=resp.status,
                media_type="application/json",
                headers={
                    "X-Response-Time": f"{elapsed:.3f}s",
                    "X-Cache-Key": cache_key or "",
                    "X-Routed-Model": target_model,
                }
            )

    except aiohttp.ClientError as e:
        await session.close()
        router.report_failure(target_model)
        logger.error(f"[Gateway] 转发失败 ({target_model}): {e}")
        raise HTTPException(status_code=502, detail=f"Upstream error: {str(e)}")
    except HTTPException:
        await session.close()
        raise
    except Exception as e:
        await session.close()
        router.report_failure(target_model)
        logger.error(f"[Gateway] 未知错误: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Internal error: {str(e)}")


async def _stream_generator(response, start_time: float, cache_key: Optional[str],
                            session, model_name: str = "", router=None):
    """流式响应生成器"""
    buffer = ""
    try:
        async for chunk in response.content.iter_any():
            yield chunk
            buffer += chunk.decode("utf-8", errors="ignore")

        elapsed = time.time() - start_time
        if cache_key:
            _log_stream_metrics(buffer, elapsed, cache_key)
        if router:
            router.report_success(model_name)
        logger.info(f"[Gateway] 流式响应正常结束: 耗时 {elapsed:.2f}s")

    except aiohttp.ClientError as e:
        if router:
            router.report_failure(model_name)
        logger.warning(f"[Gateway] 流式传输中断 (客户端可能断开): {e}")
    except Exception as e:
        if router:
            router.report_failure(model_name)
        logger.error(f"[Gateway] 流式传输错误: {e}", exc_info=True)
    finally:
        try:
            response.release()
        except:
            pass
        try:
            await session.close()
        except:
            pass


def _should_sample() -> bool:
    """判断是否应该采样记录此请求"""
    import random
    cfg = get_config()
    return random.random() < cfg.sample_rate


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

    # 独立运行时的配置加载
    cfg = load_config()
    init_gateway(cfg)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    )
    uvicorn.run(app, host=cfg.host, port=cfg.port)
