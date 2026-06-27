# adapters/anthropic.py
"""Anthropic Messages API (/v1/messages) ↔ DeepSeek Chat Completions 适配器

让 Claude 客户端能透明使用 DeepSeek 模型。
涉及最复杂的转换：role/content blocks/tools/流式全部不同。
"""

import json
import time
import uuid
import logging
from typing import Optional, List, Dict, Any, Tuple

from . import register
from .base import BaseAdapter

logger = logging.getLogger(__name__)


# ── 请求转换：Anthropic → Chat Completions ──────────────────

def _anthropic_content_to_openai(
    content, role: str
) -> List[dict]:
    """
    将 Anthropic content（字符串或 block 数组）转为一组 OpenAI 消息。

    返回消息列表（可能多条，如 tool_result 会生成多条）。
    """
    messages = []

    # content 是字符串 → 直接作为文本
    if isinstance(content, str):
        messages.append({"role": role, "content": content})
        return messages

    if not isinstance(content, list):
        messages.append({"role": role, "content": str(content) if content else ""})
        return messages

    # content 是 block 数组
    text_parts = []
    tool_calls = []
    tool_results = []

    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type", "")

        if btype == "text":
            text_parts.append(block.get("text", ""))

        elif btype == "tool_use":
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

        elif btype == "tool_result":
            tr_id = block.get("tool_use_id", "")
            tr_content = block.get("content", "")
            if isinstance(tr_content, list):
                tr_text = " ".join(
                    c.get("text", "") for c in tr_content
                    if isinstance(c, dict) and c.get("type") == "text"
                )
            else:
                tr_text = str(tr_content) if tr_content else ""
            if tr_id:
                tool_results.append({
                    "role": "tool",
                    "tool_call_id": tr_id,
                    "content": tr_text,
                })

        elif btype in ("image", "image_url"):
            text_parts.append("[图片已省略]")

    # 组装消息
    if text_parts:
        messages.append({"role": role, "content": "\n".join(text_parts)})

    if tool_calls:
        msg = {"role": "assistant", "content": None, "tool_calls": tool_calls}
        if not text_parts:
            msg["content"] = ""
        messages.append(msg)

    messages.extend(tool_results)

    if not messages:
        messages.append({"role": role, "content": ""})

    return messages


def _anthropic_tools_to_openai(tools: list) -> list:
    """Anthropic tools format → OpenAI tools format"""
    result = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        result.append({
            "type": "function",
            "function": {
                "name": tool.get("name", ""),
                "description": tool.get("description", ""),
                "parameters": tool.get("input_schema", {}),
            },
        })
    return result


# ── 响应转换：Chat Completions → Anthropic ──────────────────

def _openai_message_to_anthropic_content(msg: dict) -> list:
    """将 OpenAI 消息中的 content/tool_calls → Anthropic content blocks"""
    content = msg.get("content")
    tool_calls = msg.get("tool_calls")
    blocks = []

    if content:
        blocks.append({"type": "text", "text": content})

    if tool_calls:
        for tc in tool_calls:
            func = tc.get("function", {})
            args_raw = func.get("arguments", "{}")
            try:
                args = json.loads(args_raw) if isinstance(args_raw, str) else args_raw
            except json.JSONDecodeError:
                args = {}
            blocks.append({
                "type": "tool_use",
                "id": tc.get("id", ""),
                "name": func.get("name", ""),
                "input": args,
            })

    if not blocks:
        blocks.append({"type": "text", "text": ""})

    return blocks


def _openai_usage_to_anthropic(usage: dict) -> dict:
    """DeepSeek usage → Anthropic usage"""
    return {
        "input_tokens": usage.get("prompt_tokens", 0),
        "output_tokens": usage.get("completion_tokens", 0),
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": usage.get("prompt_cache_hit_tokens", 0),
    }


# ── 流式转换 ────────────────────────────────────────────────

class _AnthropicStreamState:
    """跟踪 Anthropic 流式状态"""

    def __init__(self):
        self.started = False
        self.content_blocks: List[dict] = []
        self.current_block_index = -1
        self.current_block_type: Optional[str] = None
        self.current_text = ""
        self.final_usage: dict = {}
        self.stop_reason = "end_turn"
        self.has_pending_tool = False

    def reset(self):
        self.started = False
        self.content_blocks = []
        self.current_block_index = -1
        self.current_block_type = None
        self.current_text = ""
        self.final_usage = {}
        self.stop_reason = "end_turn"
        self.has_pending_tool = False


@register("anthropic")
class AnthropicAdapter(BaseAdapter):
    """Anthropic Messages API 适配器"""

    def __init__(self):
        super().__init__()
        # 每个流式请求的临时状态（用 request_id 索引）
        self._stream_states: Dict[str, _AnthropicStreamState] = {}

    @property
    def name(self) -> str:
        return "anthropic"

    @property
    def routes(self) -> List[Tuple[str, str]]:
        return [("POST", "/v1/messages")]

    def to_deepseek_request(self, body: dict) -> dict:
        """将 /v1/messages 请求体 → Chat Completions 请求体"""
        messages = []

        # 1. system prompt（顶层字段 → 第一条 system 消息）
        system_val = body.get("system", "")
        if system_val:
            if isinstance(system_val, list):
                system_text = " ".join(
                    b.get("text", "") for b in system_val
                    if isinstance(b, dict) and b.get("type") == "text"
                )
            else:
                system_text = str(system_val)
            if system_text:
                messages.append({"role": "system", "content": system_text})

        # 2. messages（核心对话）
        for msg in body.get("messages", []):
            role = msg.get("role", "user")
            content = msg.get("content", "")
            converted = _anthropic_content_to_openai(content, role)
            messages.extend(converted)

        # 3. 基础字段映射
        result = {
            "messages": messages,
            "stream": body.get("stream", False),
            "model": body.get("model", ""),
        }

        # 4. 参数映射
        field_map = {
            "max_tokens": "max_tokens",
            "temperature": "temperature",
            "top_p": "top_p",
            "stop_sequences": "stop",
            "metadata": "metadata",
        }
        for anth_key, ds_key in field_map.items():
            if anth_key in body:
                result[ds_key] = body[anth_key]

        # 5. 工具映射
        if body.get("tools"):
            result["tools"] = _anthropic_tools_to_openai(body["tools"])

        # 6. tool_choice
        tc = body.get("tool_choice")
        if tc:
            if isinstance(tc, dict) and tc.get("type") == "any":
                result["tool_choice"] = "required"
            elif isinstance(tc, dict) and tc.get("type") == "tool":
                result["tool_choice"] = {
                    "type": "function",
                    "function": {"name": tc.get("name", "")},
                }
            elif tc == "any":
                result["tool_choice"] = "required"
            else:
                result["tool_choice"] = tc

        return result

    def to_deepseek_headers(self, headers: dict) -> dict:
        """移除 Anthropic 特有请求头，保留 Authorization 等"""
        result = {}
        for k, v in headers.items():
            lk = k.lower()
            # 跳过 anthropic 版本头
            if lk in ("anthropic-version", "x-api-key"):
                continue
            if lk in ("authorization", "content-type", "user-agent"):
                result[k] = v
            elif lk.startswith("x-"):
                result[k] = v
        # 如果没有 Authorization，尝试用 x-api-key
        if "Authorization" not in result:
            x_key = headers.get("x-api-key", "")
            if x_key:
                result["Authorization"] = f"Bearer {x_key}"
        return result

    def to_external_response(self, deepseek_body: dict, request_body: dict) -> dict:
        """将 DeepSeek Chat Completions 响应 → Anthropic Messages 格式"""
        choices = deepseek_body.get("choices", [])
        usage = deepseek_body.get("usage", {})

        content_blocks = []
        stop_reason = "end_turn"

        for choice in choices:
            msg = choice.get("message", {})
            blocks = _openai_message_to_anthropic_content(msg)
            content_blocks.extend(blocks)

            fr = choice.get("finish_reason", "")
            if fr == "length":
                stop_reason = "max_tokens"
            elif fr == "stop":
                stop_reason = "end_turn"
            elif fr == "tool_calls":
                stop_reason = "tool_use"

        return {
            "id": "msg_" + uuid.uuid4().hex[:24],
            "type": "message",
            "role": "assistant",
            "content": content_blocks,
            "model": deepseek_body.get("model", ""),
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": _openai_usage_to_anthropic(usage),
        }

    def to_external_stream_chunk(self, chunk: dict, request_body: dict) -> Optional[str]:
        """
        将 DeepSeek SSE chunk → Anthropic SSE 事件。

        DeepSeek (OpenAI 格式):
            data: {"choices":[{"delta":{"role":"assistant","content":"Hello"},"index":0}]}

        Anthropic 格式（不同的 event type）:
            event: content_block_delta
            data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"Hello"}}
        """
        choices = chunk.get("choices", [])
        if not choices:
            return None

        delta = choices[0].get("delta", {})
        finish_reason = choices[0].get("finish_reason")

        # 使用简单的请求级别的状态跟踪
        # 从 request_body 生成一个简单标识
        req_id = str(id(request_body))
        state = self._stream_states.get(req_id)
        if state is None:
            state = _AnthropicStreamState()
            self._stream_states[req_id] = state

        lines = []

        # 第一条（role 出现）→ message_start
        if delta.get("role") and not state.started:
            state.started = True
            state.current_block_index = 0
            state.current_block_type = "text"

            msg_id = "msg_" + uuid.uuid4().hex[:24]
            state.msg_id = msg_id

            lines.append("event: message_start")
            lines.append(json.dumps({
                "type": "message_start",
                "message": {
                    "id": msg_id,
                    "type": "message",
                    "role": "assistant",
                    "content": [],
                    "model": chunk.get("model", ""),
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": 0, "output_tokens": 0},
                },
            }, ensure_ascii=False))
            lines.append("")

            # 紧接着发 content_block_start
            lines.append("event: content_block_start")
            lines.append(json.dumps({
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            }, ensure_ascii=False))
            lines.append("")

            return "\n".join(lines)

        # 文本 delta
        content = delta.get("content", "")
        if content:
            state.current_text += content
            lines.append("event: content_block_delta")
            lines.append(json.dumps({
                "type": "content_block_delta",
                "index": max(0, state.current_block_index),
                "delta": {"type": "text_delta", "text": content},
            }, ensure_ascii=False))
            lines.append("")
            return "\n".join(lines)

        # tool_calls
        tool_calls = delta.get("tool_calls")
        if tool_calls:
            for tc in tool_calls:
                func = tc.get("function", {})
                if func.get("name"):
                    # 新的 tool_use content block
                    state.current_block_index += 1
                    state.current_block_type = "tool_use"
                    state.has_pending_tool = True

                    lines.append("event: content_block_stop")
                    lines.append(json.dumps({"type": "content_block_stop", "index": state.current_block_index - 1}, ensure_ascii=False))
                    lines.append("")

                    lines.append("event: content_block_start")
                    lines.append(json.dumps({
                        "type": "content_block_start",
                        "index": state.current_block_index,
                        "content_block": {
                            "type": "tool_use",
                            "id": tc.get("id", ""),
                            "name": func.get("name", ""),
                            "input": {},
                        },
                    }, ensure_ascii=False))
                    lines.append("")
                    return "\n".join(lines)

                # tool arguments（作为 tool_use block 的 input delta）
                args = func.get("arguments", "")
                if args:
                    # 把 arguments 作为 input 加到当前 tool_use
                    lines.append("event: content_block_delta")
                    lines.append(json.dumps({
                        "type": "content_block_delta",
                        "index": state.current_block_index,
                        "delta": {
                            "type": "input_json_delta",
                            "partial_json": args,
                        },
                    }, ensure_ascii=False))
                    lines.append("")
                    return "\n".join(lines)
            return None

        # finish
        if finish_reason:
            # 关闭当前 content block
            lines.append("event: content_block_stop")
            lines.append(json.dumps({
                "type": "content_block_stop",
                "index": max(0, state.current_block_index),
            }, ensure_ascii=False))
            lines.append("")

            # 映射 stop_reason
            anth_stop_reason = "end_turn"
            if finish_reason == "length":
                anth_stop_reason = "max_tokens"
            elif finish_reason == "tool_calls":
                anth_stop_reason = "tool_use"
            elif finish_reason == "stop":
                anth_stop_reason = "end_turn"

            usage = chunk.get("usage", {})
            anth_usage = _openai_usage_to_anthropic(usage)

            lines.append("event: message_delta")
            lines.append(json.dumps({
                "type": "message_delta",
                "delta": {
                    "stop_reason": anth_stop_reason,
                    "stop_sequence": None,
                },
                "usage": {"output_tokens": anth_usage.get("output_tokens", 0)},
            }, ensure_ascii=False))
            lines.append("")

            lines.append("event: message_stop")
            lines.append(json.dumps({"type": "message_stop"}, ensure_ascii=False))
            lines.append("")

            # 清理状态
            self._stream_states.pop(req_id, None)

            return "\n".join(lines)

        return None

    def get_error_response(self, status_code: int, message: str) -> dict:
        """返回 Anthropic 风格的错误"""
        error_type = "api_error"
        if status_code == 400:
            error_type = "invalid_request_error"
        elif status_code == 401:
            error_type = "authentication_error"
        elif status_code == 429:
            error_type = "rate_limit_error"

        return {
            "type": "error",
            "error": {
                "type": error_type,
                "message": message,
            },
        }
