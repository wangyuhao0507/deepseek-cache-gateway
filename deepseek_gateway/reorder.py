# reorder.py
"""L0/L1 消息重排引擎 - 纯函数实现，无外部依赖"""

import json
import logging
from typing import List, Dict, Any, Optional

logger = logging.getLogger(__name__)


def _extract_text_content(content: Any) -> str:
    """从 content 字段中提取纯文本，支持字符串和数组格式"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text", ""))
        return "\n".join(parts)
    return str(content)


def reorder_messages(
    messages: List[Dict[str, Any]],
    tools: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    对 messages 进行 L0/L1 重排，最大化 DeepSeek 前缀缓存命中率。

    原理：
    - L0 (稳定前缀): system 消息 + 工具定义（固定不变）
    - L1 (动态历史): user/assistant/tool 对话历史（频繁变化）

    通过将 L0 放在消息列表最前面，确保每次请求的前缀完全一致，
    从而命中 DeepSeek 的 KV Cache 优化，降低延迟和成本。

    Args:
        messages: 标准 OpenAI 格式的消息列表
        tools: 可选的工具定义列表（会被序列化到 system 消息中）

    Returns:
        重排后的消息列表（L0 在前，L1 在后）
    """
    if not isinstance(messages, list) or len(messages) == 0:
        return messages

    # 1. 提取原 system 内容
    system_content_parts = []
    other_messages = []

    for msg in messages:
        if msg.get("role") == "system":
            content = _extract_text_content(msg.get("content"))
            if content:
                system_content_parts.append(content)
        else:
            other_messages.append(msg)

    # 如果没有 system 消息，返回原始顺序
    if not system_content_parts and not tools:
        return messages

    # 2. 合并所有 system 内容
    system_content = "\n\n".join(system_content_parts)

    # 3. 如果有 tools，将其确定性序列化后追加到 system
    if tools:
        try:
            tools_str = json.dumps(tools, sort_keys=True, separators=(",", ":"))
            system_content += "\n\n## Tools\n```json\n" + tools_str + "\n```"
        except Exception as e:
            logger.warning(f"[Reorder] 工具序列化失败: {e}")

    # 4. 组装新 messages: [system, ...other]
    reordered = []
    if system_content:
        reordered.append({"role": "system", "content": system_content})
    reordered.extend(other_messages)

    logger.debug(
        f"[Reorder] 完成: {len(messages)} -> {len(reordered)} 条消息 "
        f"(L0={1 if system_content else 0}, L1={len(other_messages)})"
    )

    return reordered


def compute_cache_key(
    messages: List[Dict[str, Any]],
    tools: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """
    计算消息的缓存键（基于 L0 部分的哈希）。
    
    用于监控和调试：相同 L0 的请求应该产生相同的缓存键，
    这样可以验证缓存是否真正命中。
    """
    import hashlib

    reordered = reorder_messages(messages, tools)

    l0_part = []
    for msg in reordered:
        if msg.get("role") == "system":
            l0_part.append(msg["content"])
        else:
            break

    serialized = json.dumps(l0_part, sort_keys=True, ensure_ascii=False)
    return hashlib.md5(serialized.encode()).hexdigest()
