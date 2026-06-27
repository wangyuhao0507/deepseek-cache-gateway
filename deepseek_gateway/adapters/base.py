# adapters/base.py
"""适配器抽象基类 — 所有 API 格式适配器需实现的接口"""

from abc import ABC, abstractmethod
from typing import AsyncIterator, Optional, Dict, Any, List, Tuple


class BaseAdapter(ABC):
    """
    API 格式适配器抽象基类。

    每个适配器负责：
    1. 将外部 API 请求体 → DeepSeek Chat Completions 请求体
    2. 将 DeepSeek Chat Completions 响应体 → 外部 API 响应体
    3. 在流式场景中逐块转换 SSE 数据

    适配器不关心网络 IO、缓存、路由 — 那些由 gateway.py 统一处理。
    """

    # ── 子类必须重写 ──────────────────────────────────────────

    @property
    @abstractmethod
    def name(self) -> str:
        """适配器唯一标识，如 'responses', 'anthropic'"""
        ...

    @property
    @abstractmethod
    def routes(self) -> List[Tuple[str, str]]:
        """
        此适配器需要注册的 HTTP 路由列表。
        每项为 (http_method, path)，如:
        [("POST", "/v1/responses")]
        """
        ...

    @abstractmethod
    def to_deepseek_request(self, body: dict) -> dict:
        """
        将外部 API 请求体转为 DeepSeek Chat Completions 请求体。

        只需返回 messages / tools / stream / model / max_tokens / temperature
        等 Chat Completions 通用字段，L0/L1 重排等由 gateway 后续处理。
        """
        ...

    @abstractmethod
    def to_deepseek_headers(self, headers: dict) -> dict:
        """
        转换请求头（如移除 Anthropic 特有 Headers）。
        返回要转发到 DeepSeek 的请求头。
        """
        ...

    @abstractmethod
    def to_external_response(self, deepseek_body: dict, request_body: dict) -> dict:
        """
        将 DeepSeek Chat Completions 非流式响应体 → 外部 API 响应体。

        Args:
            deepseek_body: DeepSeek 返回的完整 JSON 响应体
            request_body: 原始请求体（可能需要其中的某些字段）
        Returns:
            转换后的外部 API 格式响应体
        """
        ...

    @abstractmethod
    def to_external_stream_chunk(self, chunk: dict, request_body: dict) -> Optional[str]:
        """
        将 DeepSeek 返回的单个 SSE 数据块 → 外部 API 格式的 SSE 文本行。

        Args:
            chunk: 从 DeepSeek SSE 流中解析出的 JSON dict
                  （choices[0].delta 已展开）
            request_body: 原始请求体（可能需要）
        Returns:
            要发送给客户端的 SSE 行（含 data: 前缀），
            或 None 表示此 chunk 不应发送给客户端，
            或空字符串表示内部处理不发送
        """
        ...

    def get_error_response(self, status_code: int, message: str) -> dict:
        """
        返回外部 API 格式的错误响应体。
        默认返回 OpenAI 格式的错误，子类可覆盖。
        """
        return {
            "error": {
                "type": "api_error",
                "code": status_code,
                "message": message,
            }
        }

    # ── 可选钩子 ─────────────────────────────────────────────

    def on_startup(self, app):
        """
        应用启动时调用。可用于注册额外路由或初始化资源。
        默认什么都不做。
        """
        pass
