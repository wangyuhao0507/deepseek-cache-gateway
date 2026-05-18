# -*- coding: utf-8 -*-
"""
DeepSeek Cache Gateway - 统一启动器 (Gateway + Monitor TUI)
"""

import os
import sys
import time
import json
import socket
import threading
import argparse
from pathlib import Path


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

    config = uvicorn.Config(
        "deepseek_gateway.gateway:app",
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


def main():
    parser = argparse.ArgumentParser(description='DeepSeek Cache Gateway')
    parser.add_argument('--host', default='0.0.0.0')
    parser.add_argument('--port', type=int, default=None)
    parser.add_argument('--no-monitor', action='store_true')

    args = parser.parse_args()
    port = args.port or int(os.environ.get('GATEWAY_PORT', '8080'))

    print("\n" + "=" * 55)
    print("  DeepSeek Cache Gateway v0.3.0")
    print("=" * 55)

    # [1] Deps
    print("\n[1/5] Checking dependencies...")
    for d in ['fastapi', 'uvicorn', 'aiohttp']:
        __import__(d)
    if not args.no_monitor:
        for d in ['rich', 'httpx']:
            __import__(d)
    print("       OK")

    # [2] API Key
    print("[2/5] Loading API Key...")
    api_key = os.environ.get('DEEPSEEK_API_KEY') or load_qwenpaw_deepseek_key()
    if not api_key:
        print("       WARNING: No API Key found")
        api_key = ""
    else:
        print(f"       OK ({api_key[:8]}...)")
    os.environ['DEEPSEEK_API_KEY'] = api_key
    os.environ['MONITOR_SAMPLE_RATE'] = '1.0'  # 记录所有请求（便于观察）

    # [3] Clean port
    print(f"[3/5] Cleaning port {port}...")
    if not check_port_available(port):
        print("       Port in use, cleaning...")
        kill_process_on_port(port)
        if not check_port_available(port):
            print("\n       ERROR: Port still in use!")
            input("\nEnter to exit...")
            return False
    else:
        print("       OK")

    # [4] Start Gateway
    print(f"[4/5] Starting Gateway on port {port}...")

    srv_thread = threading.Thread(target=_run_server, args=(args.host, port), daemon=True)
    srv_thread.start()

    print("       Waiting...", end="", flush=True)
    if not wait_for_server(port):
        print("\n\n       ERROR: Gateway failed to start!")
        input("\nEnter to exit...")
        return False
    print(" OK")

    # [5] Monitor
    print("[5/5] Starting monitor...\n")
    print("=" * 55)
    print("  Gateway : http://localhost:%d" % port)
    print("  Ctrl+C  : Stop all services")
    print("=" * 55 + "\n")

    os.environ['GATEWAY_URL'] = f'http://localhost:{port}'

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
