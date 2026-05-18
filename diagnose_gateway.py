
"""测试 Gateway 连接并诊断问题"""
import asyncio
import aiohttp
import json
from typing import Dict, Any
import os

# 测试 Gateway 健康检查
async def test_health():
    print("=" * 60)
    print("测试 1: 健康检查")
    print("=" * 60)
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get("http://localhost:8080/health") as resp:
                print(f"状态码: {resp.status}")
                data = await resp.json()
                print(f"响应: {json.dumps(data, ensure_ascii=False, indent=2)}")
                return True
    except Exception as e:
        print(f"错误: {e}")
        return False

# 测试标准 OpenAI 聊天请求
async def test_chat_completion():
    print("\n" + "=" * 60)
    print("测试 2: 标准聊天请求")
    print("=" * 60)
    
    payload = {
        "model": "deepseek-v4-flash",
        "messages": [
            {"role": "system", "content": "你是一个有用的助手。"},
            {"role": "user", "content": "你好，请介绍一下自己。"}
        ],
        "stream": False
    }
    
    print(f"\n请求载荷:")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                "http://localhost:8080/v1/chat/completions",
                json=payload,
                timeout=aiohttp.ClientTimeout(total=30)
            ) as resp:
                print(f"\n状态码: {resp.status}")
                print(f"响应头: {dict(resp.headers)}")
                
                text = await resp.text()
                print(f"\n响应内容:")
                print(text[:500])
                
                if resp.status != 200:
                    print(f"\n错误！状态码: {resp.status}")
                    return False
                
                return True
    except Exception as e:
        print(f"\n错误: {e}")
        import traceback
        traceback.print_exc()
        return False

# 测试流式请求
async def test_stream_completion():
    print("\n" + "=" * 60)
    print("测试 3: 流式聊天请求")
    print("=" * 60)
    
    payload = {
        "model": "deepseek-v4-flash",
        "messages": [
            {"role": "system", "content": "你是一个有用的助手。"},
            {"role": "user", "content": "你好，请介绍一下自己。"}
        ],
        "stream": True
    }
    
    print(f"\n请求载荷:")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                "http://localhost:8080/v1/chat/completions",
                json=payload,
                timeout=aiohttp.ClientTimeout(total=30)
            ) as resp:
                print(f"\n状态码: {resp.status}")
                
                if resp.status != 200:
                    text = await resp.text()
                    print(f"错误响应: {text}")
                    return False
                
                print("\n流式响应:")
                async for line in resp.content:
                    line_str = line.decode('utf-8').strip()
                    if line_str:
                        print(f"  {line_str}")
                
                return True
    except Exception as e:
        print(f"\n错误: {e}")
        import traceback
        traceback.print_exc()
        return False

# 主函数
async def main():
    print("\n" + "🚀" * 20)
    print("DeepSeek Gateway 诊断测试")
    print("🚀" * 20)
    
    # 检查环境变量
    print(f"\n环境变量检查:")
    api_key = os.environ.get("DEEPSEEK_API_KEY", "")
    print(f"  DEEPSEEK_API_KEY 已设置: {'是' if api_key else '否'}")
    if api_key:
        print(f"  API Key 前8位: {api_key[:8]}...")
    
    print(f"\n当前工作目录: {os.getcwd()}")
    
    # 运行测试
    results = []
    results.append(("健康检查", await test_health()))
    results.append(("标准聊天", await test_chat_completion()))
    results.append(("流式聊天", await test_stream_completion()))
    
    # 总结
    print("\n" + "=" * 60)
    print("测试结果总结")
    print("=" * 60)
    for name, success in results:
        status = "✅ 通过" if success else "❌ 失败"
        print(f"  {name}: {status}")
    
    all_ok = all(success for _, success in results)
    print(f"\n总体: {'✅ 全部通过' if all_ok else '❌ 存在问题'}")
    
    return all_ok

if __name__ == "__main__":
    success = asyncio.run(main())
    import sys
    sys.exit(0 if success else 1)

