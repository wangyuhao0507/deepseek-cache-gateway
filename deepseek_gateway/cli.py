# cli.py
"""命令行入口"""

import sys
import argparse
import logging


def main():
    """启动 DeepSeek Cache Gateway"""
    parser = argparse.ArgumentParser(
        description="DeepSeek Cache Gateway - L0/L1 缓存优化网关"
    )
    parser.add_argument(
        "--host",
        default="0.0.0.0",
        help="监听地址 (默认: 0.0.0.0)"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="监听端口 (默认: 8080 或环境变量 GATEWAY_PORT)"
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="开发模式：启用热重载"
    )
    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
        help="日志级别 (默认: INFO)"
    )

    args = parser.parse_args()

    port = args.port or int(__import__("os").environ.get("GATEWAY_PORT", "8080"))

    import os, sys

    # Windows GBK 兼容：先用 ASCII-safe 的方式打印横幅
    if sys.platform == "win32" and sys.stdout.encoding == "gbk":
        print("=" * 60)
        print("[D] DeepSeek Cache Gateway v0.1.0")
        print("=" * 60)
    else:
        print("=" * 60)
        print("\U0001f680 DeepSeek Cache Gateway v0.1.0")
        print("=" * 60)
    print(f"   监听地址: http://{args.host}:{port}")
    print(f"   API 端点:  http://{args.host}:{port}/v1/chat/completions")
    print(f"   健康检查:  http://{args.host}:{port}/health")
    print("=" * 60)
    print()

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    )

    import uvicorn
    uvicorn.run(
        "deepseek_gateway.gateway:app",
        host=args.host,
        port=port,
        reload=args.reload,
    )


if __name__ == "__main__":
    main()
