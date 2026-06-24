# -*- coding: utf-8 -*-
"""
DeepSeek Cache Gateway - 统一启动器 (Gateway + Monitor TUI)

用法:
    python -m deepseek_gateway.launch                     # 默认启动（含监控面板）
    python -m deepseek_gateway.launch --config my.yaml    # 指定配置文件
    python -m deepseek_gateway.launch --no-monitor        # 仅启动网关
    python -m deepseek_gateway.launch --daemon            # 后台运行
"""

import os
import sys
import time
import json
import socket
import threading
import argparse
import logging
from pathlib import Path

from . import __version__
from .config import GatewayConfig, load_config, write_default_config


def kill_process_on_port(port):
    """终止占用指定端口的进程"""
    try:
        if os.name == 'nt':
            import subprocess
            result = subprocess.run(
                ['netstat', '-ano'],
                capture_output=True, text=True, timeout=5
            )
            for line in result.stdout.split('\n'):
                if f':{port}' in line and 'LISTENING' in line:
                    pid = line.strip().split()[-1]
                    print(f"   Killing PID {pid}...")
                    subprocess.run(['taskkill', '/F', '/PID', pid],
                                   capture_output=True, timeout=5)
        else:
            import subprocess
            subprocess.run(['fuser', '-k', f'{port}/tcp'],
                          capture_output=True, timeout=5)
        time.sleep(1)
        return True
    except Exception as e:
        print(f"   Clean error: {e}")
        return False


def check_port_available(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(1)
    try:
        r = sock.connect_ex(('127.0.0.1', port))
        sock.close()
        return r != 0
    except:
        sock.close()
        return True


def load_qwenpaw_deepseek_key():
    secret_dir = Path.home() / ".qwenpaw.secret" / "providers"
    p = secret_dir / "builtin" / "deepseek.json"
    if not p.exists():
        return None
    try:
        with open(p, 'r', encoding='utf-8') as f:
            config = json.load(f)
        key = config.get('api_key', '')
        if not key:
            return None
        if key.startswith('ENC:'):
            try:
                from qwenpaw.security.secret_store import decrypt_dict_fields, PROVIDER_SECRET_FIELDS
                d = decrypt_dict_fields({'api_key': key}, PROVIDER_SECRET_FIELDS)
                return d['api_key']
            except:
                return None
        return key
    except:
        return None


def wait_for_server(port, timeout=15):
    import httpx
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            r = httpx.get(f"http://127.0.0.1:{port}/health", timeout=1.0)
            if r.status_code == 200:
                return True
        except:
            pass
        time.sleep(0.3)
    return False


def _run_server(host, port):
    """在独立线程中运行 uvicorn server（带独立事件循环）"""
    import asyncio
    import uvicorn

    from .gateway import app

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="error",
        access_log=False,
    )
    server = uvicorn.Server(config)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(server.serve())
    finally:
        try:
            loop.close()
        except:
            pass


def write_default_config_interactive(config_path: Path):
    """交互式生成配置文件"""
    print(f"\n📝 生成默认配置文件: {config_path}")
    write_default_config(config_path)
    print("   已创建，请编辑后重新启动。")
    print("   或者直接设置环境变量 DEEPSEEK_API_KEY 使用")


def main():
    parser = argparse.ArgumentParser(
        description=f"DeepSeek Cache Gateway v{__version__}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python -m deepseek_gateway.launch                        # 默认启动
  python -m deepseek_gateway.launch --config my.yaml        # 指定配置
  python -m deepseek_gateway.launch --no-monitor            # 仅网关
  python -m deepseek_gateway.launch --daemon                # 后台运行
  python -m deepseek_gateway.launch --init-config           # 生成默认配置
        """
    )
    parser.add_argument('--host', default=None, help='监听地址（覆盖配置文件）')
    parser.add_argument('--port', type=int, default=None, help='监听端口（覆盖配置文件）')
    parser.add_argument('--config', default=None, help='配置文件路径')
    parser.add_argument('--no-monitor', action='store_true', help='不启动监控面板')
    parser.add_argument('--daemon', action='store_true', help='后台运行（无窗口）')
    parser.add_argument('--init-config', action='store_true', help='生成默认配置文件并退出')
    parser.add_argument('--log-level', default='INFO',
                        choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'])

    args = parser.parse_args()

    # ── 生成默认配置文件 ──────────────────────────────────
    if args.init_config:
        write_default_config_interactive(Path.cwd() / "config.yaml")
        return True

    # ── 加载配置 ──────────────────────────────────────────
    cfg = load_config(args.config)

    # 命令行参数覆盖
    if args.host:
        cfg.host = args.host
    if args.port:
        cfg.port = args.port
    if args.daemon:
        cfg.daemon = True
    if args.no_monitor:
        pass  # 后面用 args 判断

    # API Key 后备：QwenPaw 自动解密
    if not cfg.api_key:
        key = load_qwenpaw_deepseek_key()
        if key:
            cfg.api_key = key

    # ── banner ────────────────────────────────────────────
    print("\n" + "=" * 55)
    print(f"  DeepSeek Cache Gateway v{__version__}")
    print("=" * 55)

    # [1] 依赖检查
    print("\n[1/5] Checking dependencies...")
    for d in ['fastapi', 'uvicorn', 'aiohttp']:
        __import__(d)
    if not args.no_monitor:
        for d in ['rich', 'httpx']:
            __import__(d)
    print("       OK")

    # [2] API Key
    print("[2/5] Loading API Key...")
    if cfg.api_key:
        print(f"       OK ({cfg.api_key[:8]}...{cfg.api_key[-4:]})")
    else:
        print("       WARNING: No API Key found (网关可启动但无法转发请求)")
        print("       设置方法: config.yaml 或环境变量 DEEPSEEK_API_KEY")
    os.environ['DEEPSEEK_API_KEY'] = cfg.api_key

    # [3] 清理端口
    print(f"[3/5] Cleaning port {cfg.port}...")
    if not check_port_available(cfg.port):
        print("       Port in use, cleaning...")
        kill_process_on_port(cfg.port)
        if not check_port_available(cfg.port):
            print("\n       ERROR: Port still in use!")
            input("\nEnter to exit...")
            return False
    else:
        print("       OK")

    # [4] 初始化网关 + 启动服务
    print(f"[4/5] Starting Gateway on port {cfg.port}...")

    # 将配置注入 gateway 模块
    from .gateway import init_gateway
    init_gateway(cfg)

    srv_thread = threading.Thread(
        target=_run_server, args=(cfg.host, cfg.port), daemon=True
    )
    srv_thread.start()

    print("       Waiting...", end="", flush=True)
    if not wait_for_server(cfg.port):
        print("\n\n       ERROR: Gateway failed to start!")
        input("\nEnter to exit...")
        return False
    print(" OK")

    # [5] 启动完成
    print("[5/5] Starting...\n")
    print("=" * 55)
    print(f"  Gateway   : http://localhost:{cfg.port}")
    print(f"  API 端点  : http://localhost:{cfg.port}/v1/chat/completions")
    print(f"  Model     : {cfg.model}")
    print(f"  缓存预热  : {'开' if cfg.warmup_enabled else '关'}")
    print(f"  Ctrl+C    : Stop all services")
    print("=" * 55 + "\n")

    os.environ['GATEWAY_URL'] = f'http://localhost:{cfg.port}'

    # 后台运行模式（Windows 隐藏控制台）
    if cfg.daemon and os.name == 'nt':
        print("🕶️  Daemon mode: 运行中，关闭此窗口将停止服务")
        try:
            while True:
                time.sleep(60)
        except KeyboardInterrupt:
            pass
        return True

    try:
        if args.no_monitor:
            while True:
                time.sleep(1)
        else:
            from .monitor import main as monitor_main
            monitor_main()
    except ImportError:
        from deepseek_gateway.monitor import main as monitor_main
        monitor_main()
    except KeyboardInterrupt:
        print("\n\nStopping...")
    except Exception as e:
        print(f"\nMonitor error: {e}")

    print("Goodbye!")
    return True


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
