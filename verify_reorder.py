# -*- coding: utf- -*-
"""
缓存重排效果验证工具

功能：
1. 模拟 QwenPaw 的典型请求格式
2. 展示 L0/L1 重排前后的消息结构差异
3. 计算并展示缓存键（相同 L0 → 相同 key）
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from deepseek_gateway.reorder import reorder_messages, compute_cache_key


def build_qwenpaw_style_request():
    """构建一个模拟 QwenPaw 的典型请求（含 tools + 长对话）"""
    
    messages = [
        # 用户消息在前（QwenPaw 实际顺序可能如此）
        {"role": "user", "content": "你好"},
        {"role": "assistant", "content": "你好！有什么可以帮助你的？"},
        {"role": "user", "content": "帮我写个 Python 函数"},
        
        # system 消息混在中间（模拟实际场景）
        {
            "role": "system",
            "content": [{"type": "text", "text": "你是一个编程助手，擅长 Python 和数据分析。"}]
        },
        
        # tool 调用链
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": "call_001",
                "type": "function",
                "function": {"name": "write_file", "arguments": '{"path": "test.py"}'}
            }]
        },
        {
            "role": "tool",
            "tool_call_id": "call_001",
            "content": "文件已写入成功"
        },
        
        # 更多对话
        {"role": "assistant", "content": "已为你创建文件。还需要什么？"},
        {"role": "user", "content": "运行一下看看"},
        
        # 又一个 tool 调用
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": "call_002",
                "type": "function",
                "function": {"name": "run_command", "arguments": '{"cmd": "python test.py"}'}
            }]
        },
        {
            "role": "tool",
            "tool_call_id": "call_002",
            "content": "输出: Hello World!"
        },
        
        # 最新用户消息
        {"role": "user", "content": "解释一下输出结果"},
    ]
    
    tools = [
        {
            "type": "function",
            "function": {
                "name": "write_file",
                "description": "写入文件",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                    "required": ["path", "content"]
                }
            }
        },
        {
            "type": "function",
            "function": {
                "name": "run_command",
                "description": "执行命令",
                "parameters": {
                    "type": "object",
                    "properties": {"cmd": {"type": "string"}},
                    "required": ["cmd"]
                }
            }
        }
    ]
    
    return messages, tools


def print_message_summary(messages, label=""):
    """打印消息摘要"""
    print(f"\n{'='*60}")
    print(f"📋 {label} (共 {len(messages)} 条)")
    print(f"{'='*60}")
    for i, msg in enumerate(messages):
        role = msg.get("role", "?")
        content = msg.get("content")
        
        if isinstance(content, list):
            content_preview = f"[列表 {len(content)} 项]"
        elif isinstance(content, str):
            content_preview = content[:50] + ("..." if len(content) > 50 else "")
        else:
            content_preview = str(content)[:30]
        
        extra = ""
        if "tool_call_id" in msg:
            extra += f" | tool_call_id={msg['tool_call_id'][:12]}..."
        if "tool_calls" in msg:
            tc_names = [tc["function"]["name"] for tc in msg["tool_calls"]]
            extra += f" | tool_calls={tc_names}"
        if "name" in msg:
            extra += f" | name={msg['name']}"
        
        print(f"  [{i:2d}] {role:10s} {content_preview}{extra}")


def main():
    print("\n" + "🔍" * 20)
    print("DeepSeek Cache Gateway - 缓存重排验证工具")
    print("🔍" * 20)
    
    messages, tools = build_qwenpaw_style_request()
    
    # 1. 显示原始消息
    print_message_summary(messages, "原始消息（QwenPaw 发出的顺序）")
    
    # 2. 显示重排后消息
    reordered = reorder_messages(messages, tools)
    print_message_summary(reordered, "L0/L1 重排后（发给 DeepSeek 的顺序）")
    
    # 3. 分析 L0 / L1 分布
    print(f"\n{'='*60}")
    print("📊 L0/L1 分布分析")
    print(f"{'='*60}")
    
    l0_msgs = []
    l1_msgs = []
    for i, msg in enumerate(reordered):
        if msg.get("role") == "system":
            l0_msgs.append(i)
        else:
            l1_msgs.append(i)
    
    print(f"  L0 (稳定前缀): 索引 {l0_msgs} — 共 {len(l0_msgs)} 条 system 消息")
    print(f"  L1 (动态历史): 索引 {l1_msgs} — 共 {len(l1_msgs)} 条动态消息")
    
    # 4. 验证 system 是否在最前面
    if l0_msgs and l1_msgs:
        last_l0 = max(l0_msgs)
        first_l1 = min(l1_msgs)
        if last_l0 < first_l1:
            print(f"  ✅ 正确：所有 L0 (system) 都在 L1 之前")
        else:
            print(f"  ❌ 异常：L0 和 L1 交叉了！")
    
    # 5. Tools 序列化检查
    sys_msg = reordered[0] if reordered and reordered[0].get("role") == "system" else None
    if sys_msg and "## Tools" in (sys_msg.get("content") or ""):
        print(f"  ✅ Tools 已序列化到 System 消息中")
    else:
        print(f"  ⚠️  未检测到 Tools 序列化（可能无 tools 参数）")
    
    # 6. 缓存键稳定性测试
    print(f"\n{'='*60}")
    print("🔑 缓存键稳定性测试")
    print(f"{'='*60}")
    
    key1 = compute_cache_key(messages, tools)
    
    # 构造第二个请求（L0 相同，L1 不同）
    messages2 = list(messages)
    messages2.append({"role": "user", "content": "再问一个问题"})
    key2 = compute_cache_key(messages2, tools)
    
    # 构造第三个请求（L0 不同）
    messages3 = list(messages)
    messages3.append({
        "role": "system",
        "content": "额外的系统指令，会改变 L0"
    })
    key3 = compute_cache_key(messages3, tools)
    
    print(f"  请求 1 (原始):           {key1[:16]}...")
    print(f"  请求 2 (L0 相同 + 新消息): {key2[:16]}...  {'✅ 与请求1相同' if key1 == key2 else '❌ 不同！'}")
    print(f"  请求 3 (L0 改变):        {key3[:16]}...  {'❌ 与请求1不同（正确）' if key1 != key3 else '✅ 相同'}")
    
    if key1 == key2:
        print(f"\n  🎉 结论：L0 不变时缓存键稳定 → DeepSeek 可复用前缀缓存！")
    
    # 7. 总结
    print(f"\n{'='*60}")
    print("✅ 验证完成")
    print(f"{'='*60}")
    print("""
缓存重排器工作原理：
  ① 收到 QwenPaw 的请求（消息顺序混乱）
  ② 提取所有 system 消息 → 合并为 L0（放在最前面）
  ③ 将 tools 定义序列化 → 追加到 L0
  ④ 其余 user/assistant/tool 保持原序作为 L1
  ⑤ 发送给 DeepSeek API
  
为什么能省钱？
  - L0 部分在多次请求间保持不变
  - DeepSeek 服务端可以缓存 L0 的计算结果
  - 缓存命中的 token 价格约便宜 50%
  
查看实际命中率：
  - 在 Gateway 终端窗口找 [Metrics-Stream] 行
  - 设置 MONITOR_SAMPLE_RATE=1.0 可记录每次请求
""")


if __name__ == "__main__":
    main()
