# adapters/responses.py
"""OpenAI Responses API (/v1/responses) ↔ DeepSeek Chat Completions 适配器

用途：让 Codex（wire_api="responses"）等使用 Responses API 的工具
      能通过本网关使用 DeepSeek 模型。
"""

import json
import time
import uuid
import logging
from typing import Optional, List, Dict, Any, Tuple

from . import register
from .base import BaseAdapter

logger = logging.getLogger(__name__)


def _input_item_to_message(item: dict) -> Optional[dict]:
    """将 Responses API 的 input item → Chat Completions message"""
    role = item.get("role", "user")
    content_val = item.get("content")

    if content_val is None:
        return {"role": role, "content": ""}

    # content 是字符串 → 直接透传
    if isinstance(content_val, str):
        return {"role": role, "content": content_val}

    # content 是数组 → 提取文本
    if isinstance(content_val, list):
        texts = []
        for block in content_val:
            if isinstance(block, dict):
                btype = block.get("type", "")
                if btype in ("input_text", "text"):
                    texts.append(block.get("text", ""))
                elif btype == "input_image":
                    texts.append("[图片已省略]")
                elif btype in ("tool_use", "tool_result"):
                    # tool_use / tool_result block 格式
                    if btype == "tool_use":
                        tc_id = block.get("id", "")
                        tc_name = block.get("name", "")
                        tc_input = block.get("input", {})
                        return {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{
                                "id": tc_id,
                                "type": "function",
                                "function": {
                                    "name": tc_name,
                                    "arguments": json.dumps(tc_input, ensure_ascii=False),
                                },
                            }],
                        }
                    elif btype == "tool_result":
                        tr_id = block.get("tool_use_id") or block.get("id", "")
                        tr_content = block.get("content", "")
                        if isinstance(tr_content, list):
                            tr_content = " ".join(
                                c.get("text", "") for c in tr_content
                                if isinstance(c, dict) and c.get("type") == "text"
                            )
                        return {
                            "role": "tool",
                            "tool_call_id": tr_id,
                            "content": str(tr_content) if tr_content else "",
                        }
        if texts:
            return {"role": role, "content": "\n".join(texts)}
        if not texts:
            return {"role": role, "content": ""}

    return {"role": role, "content": str(content_val)}


def _message_to_output_item(msg: dict) -> Optional[dict]:
    """将 Chat Completions message → Responses API output item"""
    role = msg.get("role", "assistant")
    content = msg.get("content")
    tool_calls = msg.get("tool_calls")

    if content and not tool_calls:
        return {
            "type": "message",
            "id": "msg_" + uuid.uuid4().hex[:24],
            "role": role,
            "content": [
                {
                    "type": "output_text",
                    "text": content,
                    "annotations": [],
                }
            ],
        }

    if tool_calls:
        content_blocks = []
        if content:
            content_blocks.append({
                "type": "output_text",
                "text": content,
                "annotations": [],
            })
        for tc in tool_calls:
            func = tc.get("function", {})
            content_blocks.append({
                "type": "tool_use",
                "id": tc.get("id", ""),
                "name": func.get("name", ""),
                "input": json.loads(func.get("arguments", "{}")),
            })
        return {
            "type": "message",
            "id": "msg_" + uuid.uuid4().hex[:24],
            "role": role,
            "content": content_blocks,
        }

    # 空内容（finish_reason=stop 的最后一个 chunk）
    if content is None:
        return None

    return {
        "type": "message",
        "id": "msg_" + uuid.uuid4().hex[:24],
        "role": role,
        "content": [
            {
                "type": "output_text",
                "text": content or "",
                "annotations": [],
            }
        ],
    }


def _convert_tools(tools: list) -> list:
    """Responses API tools → OpenAI tools (基本一致，透传)"""
    return tools


def _responses_usage_to_openai(usage: dict) -> dict:
    """DeepSeek usage → Responses API 风格的 usage"""
    return {
        "input_tokens": usage.get("prompt_tokens", 0),
        "output_tokens": usage.get("completion_tokens", 0),
        "input_tokens_cache_hit": usage.get("prompt_cache_hit_tokens", 0),
        "total_tokens": usage.get("total_tokens", 0),
    }


@register("responses")
class ResponsesAdapter(BaseAdapter):
    """OpenAI Responses API 适配器"""

    @property
    def name(self) -> str:
        return "responses"

    @property
    def routes(self) -> List[Tuple[str, str]]:
        return [("POST", "/v1/responses")]

    def to_deepseek_request(self, body: dict) -> dict:
        """将 /v1/responses 请求体 → Chat Completions 请求体"""
        # 1. 提取 input → messages
        raw_input = body.get("input", [])
        messages = []
        for item in raw_input:
            msg = _input_item_to_message(item)
            if msg:
                messages.append(msg)

        # 如果 input 是字符串（简化格式），直接转为 user 消息
        if isinstance(raw_input, str):
            messages = [{"role": "user", "content": raw_input}]

        # 如果 input 是单个 dict，转成单条消息
        if isinstance(raw_input, dict):
            msg = _input_item_to_message(raw_input)
            if msg:
                messages = [msg]

        # 2. 处理 instructions（追加到 system prompt）
        instructions = body.get("instructions", "")
        if instructions:
            has_system = any(m.get("role") == "system" for m in messages)
            if has_system:
                # 追加到已有的 system 消息
                for m in messages:
                    if m.get("role") == "system":
                        m["content"] = m["content"] + "\n\n" + instructions
                        break
            else:
                messages.insert(0, {"role": "system", "content": instructions})

        # 3. 字段映射
        result = {
            "messages": messages,
            "stream": body.get("stream", False),
            "model": body.get("model", ""),
        }

        # 可选字段映射
        field_map = {
            "max_output_tokens": "max_tokens",
            "temperature": "temperature",
            "top_p": "top_p",
            "stop": "stop",
            "frequency_penalty": "frequency_penalty",
            "presence_penalty": "presence_penalty",
            "seed": "seed",
        }
        for resp_key, ds_key in field_map.items():
            if resp_key in body:
                result[ds_key] = body[resp_key]

        # 4. 工具映射
        if body.get("tools"):
            result["tools"] = _convert_tools(body["tools"])
        if body.get("tool_choice"):
            result["tool_choice"] = body["tool_choice"]

        # 5. metadata（透传）
        if body.get("metadata"):
            result["metadata"] = body["metadata"]

        return result

    def to_deepseek_headers(self, headers: dict) -> dict:
        """透传 Authorization，移除 OpenAI 特有头"""
        result = {}
        for k, v in headers.items():
            lk = k.lower()
            if lk in ("authorization", "content-type", "user-agent"):
                result[k] = v
            elif lk.startswith("x-"):
                result[k] = v
        return result

    def to_external_response(self, deepseek_body: dict, request_body: dict) -> dict:
        """将 DeepSeek Chat Completions 响应 → Responses API 格式"""
        choices = deepseek_body.get("choices", [])
        usage = deepseek_body.get("usage", {})

        output_items = []
        finish_reason = "completed"
        for choice in choices:
            msg = choice.get("message", {})
            item = _message_to_output_item(msg)
            if item:
                output_items.append(item)
            fr = choice.get("finish_reason", "")
            if fr == "length":
                finish_reason = "incomplete"
            elif fr == "content_filter":
                finish_reason = "incomplete"

        return {
            "id": "resp_" + uuid.uuid4().hex[:24],
            "object": "response",
            "created_at": int(time.time()),
            "status": finish_reason,
            "model": deepseek_body.get("model", ""),
            "output": output_items,
            "usage": _responses_usage_to_openai(usage),
        }

    def to_external_stream_chunk(self, chunk: dict, request_body: dict) -> Optional[str]:
        """
        将 DeepSeek SSE chunk → Responses API SSE 行。

        DeepSeek 标准 OpenAI SSE 格式:
            data: {"choices":[{"delta":{"role":"assistant","content":"Hello"},"index":0}]}

        Responses API SSE 格式:
            event: response.output_text.delta
            data: {"delta":"...","type":"output_text"}

            最后:
            event: response.completed
            data: {"response":{...}}
        """
        choices = chunk.get("choices", [])
        if not choices:
            return None

        delta = choices[0].get("delta", {})
        finish_reason = choices[0].get("finish_reason")

        # 第一条（role 出现）→ 发 output_item.added + content_part.added
        if delta.get("role"):
            msg_id = "msg_" + uuid.uuid4().hex[:24]
            output_item = {
                "type": "message",
                "id": msg_id,
                "role": "assistant",
                "content": [{"type": "output_text", "text": "", "annotations": []}],
            }
            content_part = {"type": "output_text", "text": "", "annotations": []}
            lines = []
            lines.append("event: response.output_item.added")
            lines.append(f"data: {json.dumps(output_item, ensure_ascii=False)}")
            lines.append("")
            lines.append("event: response.content_part.added")
            lines.append(f"data: {json.dumps(content_part, ensure_ascii=False)}")
            lines.append("")
            return "\n".join(lines)

        content = delta.get("content", "")
        if content:
            # 文本块
            lines = []
            lines.append("event: response.output_text.delta")
            lines.append(f'data: {json.dumps({"delta":content,"type":"output_text"}, ensure_ascii=False)}')
            lines.append("")
            return "\n".join(lines)

        # tool_calls
        tool_calls = delta.get("tool_calls")
        if tool_calls:
            # 简单处理：把 tool_calls 以 output_text.delta 形式发送（简化）
            # 真实场景需要更复杂的 event 序列
            for tc in tool_calls:
                func = tc.get("function", {})
                if func.get("name"):
                    lines = []
                    lines.append("event: response.output_item.added")
                    lines.append(f'data: {json.dumps({"type":"function_use","id":tc.get("id",""),"name":func.get("name",""),"input":{}}, ensure_ascii=False)}')
                    lines.append("")
                    return "\n".join(lines)
                if func.get("arguments"):
                    lines = []
                    lines.append("event: response.output_text.delta")
                    lines.append(f'data: {json.dumps({"delta":func["arguments"],"type":"output_text"}, ensure_ascii=False)}')
                    lines.append("")
                    return "\n".join(lines)
            return None

        # finish (含 usage)
        if finish_reason:
            # 从 chunk 中提取 usage（openai 流式最后一个 chunk 可能带 usage）
            usage = chunk.get("usage", {})
            response_obj = self.to_external_response(
                {"choices": [], "usage": usage, "model": chunk.get("model", "")},
                request_body,
            )
            lines = []
            lines.append("event: response.completed")
            lines.append(f"data: {json.dumps(response_obj, ensure_ascii=False)}")
            lines.append("")
            return "\n".join(lines)

        return None

    def get_error_response(self, status_code: int, message: str) -> dict:
        return {
            "error": {
                "type": "invalid_request_error" if status_code < 500 else "server_error",
                "code": f"http_{status_code}",
                "message": message,
            }
        }
