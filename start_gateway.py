# -*- coding: utf-8 -*-
"""
DeepSeek Cache Gateway - 智能启动脚本

功能：
1. 自动从 QwenPaw 配置读取 DeepSeek API Key（解密）
2. 设置环境变量并启动 Gateway
3. 提供完整的诊断信息

使用方法：
    python start_gateway.py
    python start_gateway.py --port 8081
    python start_gateway.py --reload  # 开发模式
"""

import os
import sys
import json
import argparse
from pathlib import Path


def load_qwenpaw_deepseek_key():
    """从 QwenPaw 配置中加载并解密 DeepSeek API Key"""
    secret_dir = Path.home() / ".qwenpaw.secret" / "providers"
    deepseek_config_path = secret_dir / "builtin" / "deepseek.json"

    if not deepseek_config_path.exists():
        print(f"❌ 未找到 QwenPaw DeepSeek 配置")
        print(f"   预期路径: {deepseek_config_path}")
        return None

    try:
        with open(deepseek_config_path, 'r', encoding='utf-8') as f:
            config = json.load(f)

        encrypted_key = config.get('api_key', '')

        if not encrypted_key:
            print("❌ DeepSeek 配置中未找到 API Key")
            return None

        # 尝试解密
        if encrypted_key.startswith('ENC:'):
            try:
                from qwenpaw.security.secret_store import decrypt_dict_fields, PROVIDER_SECRET_FIELDS

                # 创建临时字典用于解密
                temp_dict = {'api_key': encrypted_key}
                decrypted = decrypt_dict_fields(temp_dict, PROVIDER_SECRET_FIELDS)
                api_key = decrypted['api_key']

                print(f"✅ 成功从 QwenPaw 配置解密 API Key")
                print(f"   Key 前缀: {api_key[:8]}...{api_key[-4:]}")
                return api_key

            except ImportError:
                print(f"⚠️  无法导入 QwenPaw 解密模块")
                print(f"   请手动设置 DEEPSEEK_API_KEY 环境变量")
                return None
            except Exception as e:
                print(f"⚠️  解密失败: {e}")
                return None
        else:
            # 未加密的 key（明文）
            print(f"✅ 找到明文 API Key")
            return encrypted_key

    except Exception as e:
        print(f"❌ 读取配置失败: {e}")
        return None


def check_port_available(port):
    """检查端口是否可用"""
    import socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(1)
    try:
        result = sock.connect_ex(('127.0.0.1', port))
        if result == 0:
            print(f"⚠️  端口 {port} 已被占用")
            sock.close()
            return False
        sock.close()
        return True
    except:
        sock.close()
        return True


def main():
    parser = argparse.ArgumentParser(
        description='DeepSeek Cache Gateway - 智能启动器'
    )
    parser.add_argument('--host', default='0.0.0.0', help='监听地址')
    parser.add_argument('--port', type=int, default=None, help='监听端口')
    parser.add_argument('--reload', action='store_true', help='开发模式（热重载）')
    parser.add_argument('--log-level', default='INFO',
                        choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'])
    parser.add_argument('--skip-key-check', action='store_true',
                        help='跳过 API Key 检查')

    args = parser.parse_args()

    port = args.port or int(os.environ.get('GATEWAY_PORT', '8080'))

    print("\n" + "🚀" * 20)
    print("DeepSeek Cache Gateway - 智能启动器")
    print("🚀" * 20 + "\n")

    # ========== Step 1: 检查依赖 ==========
    print("📋 Step 1: 检查依赖")
    print("-" * 60)

    missing_deps = []
    for dep in ['fastapi', 'uvicorn', 'aiohttp']:
        try:
            __import__(dep)
            print(f"✅ {dep}")
        except ImportError:
            print(f"❌ {dep} (未安装)")
            missing_deps.append(dep)

    if missing_deps:
        print(f"\n❌ 缺少依赖，请运行:")
        print(f"   pip install {' '.join(missing_deps)}")
        return False

    # ========== Step 2: 加载 API Key ==========
    print(f"\n🔑 Step 2: 加载 API Key")
    print("-" * 60)

    api_key = None

    # 优先级：环境变量 > QwenPaw 配置 > 手动输入
    if os.environ.get('DEEPSEEK_API_KEY'):
        api_key = os.environ['DEEPSEEK_API_KEY']
        print(f"✅ 从环境变量 DEEPSEEK_API_KEY 加载")
        print(f"   Key 前缀: {api_key[:8]}...{api_key[-4:]}")
    elif not args.skip_key_check:
        api_key = load_qwenpaw_deepseek_key()

        if not api_key:
            print(f"\n⚠️  未找到 API Key，Gateway 将无法转发请求")
            print(f"\n解决方案:")
            print(f"  1. 设置环境变量:")
            print(f"     $env:DEEPSEEK_API_KEY=\"sk-your-key\"")
            print(f"  2. 或在 QwenPaw 中配置 DeepSeek provider")
            print(f"  3. 或使用 --skip-key-check 参数跳过检查")

            # 仍然继续启动，但会报错
            api_key = ""

    # 设置环境变量
    if api_key:
        os.environ['DEEPSEEK_API_KEY'] = api_key

    # ========== Step 3: 检查端口 ==========
    print(f"\n🌐 Step 3: 检查端口")
    print("-" * 60)

    if not check_port_available(port):
        print(f"\n❌ 端口 {port} 被占用，请:")
        print(f"  1. 终止占用端口的进程")
        print(f"  2. 或使用其他端口: --port {port + 1}")
        return False

    print(f"✅ 端口 {port} 可用")

    # ========== Step 4: 启动 Gateway ==========
    print(f"\n🚀 Step 4: 启动 Gateway")
    print("-" * 60)

    print(f"配置信息:")
    print(f"  监听地址: http://{args.host}:{port}")
    print(f"  API 端点:  http://{args.host}:{port}/v1/chat/completions")
    print(f"  健康检查:  http://{args.host}:{port}/health")
    print(f"  开发模式:  {'开启' if args.reload else '关闭'}")
    print(f"  日志级别:  {args.log_level}")
    print()

    print("=" * 60)
    print("🎉 Gateway 启动中...")
    print("=" * 60)
    print()

    # 导入并启动
    import uvicorn
    import logging

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    )

    try:
        uvicorn.run(
            "deepseek_gateway.gateway:app",
            host=args.host,
            port=port,
            reload=args.reload,
        )
    except KeyboardInterrupt:
        print(f"\n\n👋 Gateway 已停止")
    except Exception as e:
        print(f"\n\n❌ 启动失败: {e}")
        import traceback
        traceback.print_exc()
        return False

    return True


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
