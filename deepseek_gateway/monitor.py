# -*- coding: utf-8 -*-
"""
DeepSeek Cache Gateway - Real-time Monitor Dashboard
"""

import os
import sys
import time
import json
from pathlib import Path
from datetime import datetime
from typing import List, Dict, Any, Optional

sys.path.insert(0, str(Path(__file__).parent))

try:
    import httpx
    from rich.console import Console
    from rich.live import Live
    from rich.layout import Layout
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
except ImportError:
    print("Missing deps: pip install rich httpx")
    sys.exit(1)

console = Console()

GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://localhost:8080")
REFRESH_INTERVAL = float(os.environ.get("MONITOR_REFRESH", "2.0"))


def fetch_metrics() -> Optional[Dict[str, Any]]:
    """Fetch metrics from gateway"""
    try:
        resp = httpx.get(f"{GATEWAY_URL}/metrics", timeout=3.0)
        if resp.status_code == 200:
            return resp.json()
    except Exception:
        pass
    return None


def fetch_adapters() -> Optional[Dict[str, Any]]:
    """Fetch adapter status from gateway"""
    try:
        resp = httpx.get(f"{GATEWAY_URL}/adapter-status", timeout=3.0)
        if resp.status_code == 200:
            return resp.json()
    except Exception:
        pass
    return None


def format_uptime(seconds: float) -> str:
    seconds = int(seconds)
    h, m, s = seconds // 3600, (seconds % 3600) // 60, seconds % 60
    if h > 0:
        return f"{h}h {m}m {s}s"
    elif m > 0:
        return f"{m}m {s}s"
    return f"{s}s"


def render_header(metrics: Optional[Dict]) -> str:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    uptime = format_uptime(metrics.get("uptime_seconds", 0)) if metrics else "0s"
    
    text = Text()
    text.append(" DeepSeek Cache Gateway ", style="bold white on blue")
    text.append(" v0.3.0 ", style="bold black on green")
    text.append(f"  |  {now}  |  Uptime: {uptime} ", style="dim")
    return str(text)


def render_stats(metrics: Optional[Dict]) -> str:
    if not metrics:
        return "[dim]Waiting for data...[/]"
    
    total = metrics.get("total_requests", 0)
    ok = metrics.get("success_requests", 0)
    err = metrics.get("error_requests", 0)
    avg_t = metrics.get("avg_response_time", 0)
    rate = metrics.get("avg_cache_hit_rate", 0)
    overall = metrics.get("overall_cache_rate", 0)
    p_tok = metrics.get("total_prompt_tokens", 0)
    c_tok = metrics.get("total_completion_tokens", 0)
    ch_tok = metrics.get("total_cache_hit_tokens", 0)
    
    rate_color = "green" if rate >= 50 else "yellow" if rate >= 20 else "red"
    overall_color = "green" if overall >= 50 else "yellow" if overall >= 20 else "red"
    
    lines = [
        f"[cyan]Total Requests:[/]       [white]{total}[/]  ([green]{ok}[/] ok / [red]{err}[/] err)",
        f"[cyan]Avg Response Time:[/]     [white]{avg_t:.2f}s[/]",
        f"[cyan]Recent Hit Rate:[/]      [{rate_color}]{rate:.1f}%[/{rate_color}]",
        f"[cyan]Overall Hit Rate:[/]     [{overall_color}]{overall:.1f}%[/{overall_color}]",
        f"[cyan]Prompt Tokens:[/]        [white]{p_tok:,}[/]",
        f"[cyan]Completion Tokens:[/]    [white]{c_tok:,}[/]",
        f"[cyan]Cache Hit Tokens:[/]     [green]{ch_tok:,}[/]",
    ]
    
    return "\n".join(lines)


def render_recent(metrics: Optional[Dict]) -> str:
    recent = metrics.get("recent_requests", []) if metrics else []
    
    if not recent:
        return "[dim]No requests yet[/]"
    
    lines = []
    for i, req in enumerate(reversed(recent[-8:])):
        t = req.get("time", 0)
        pt = req.get("prompt_tokens", 0)
        ct = req.get("completion_tokens", 0)
        ch = req.get("cache_hit_tokens", 0)
        pr = (ch / pt * 100) if pt > 0 else 0
        st = req.get("status", "?")
        
        t_color = "green" if t < 5 else "yellow" if t < 15 else "red"
        pr_color = "green" if pr >= 70 else "yellow" if pr >= 30 else "dim"
        st_color = "green" if st == "ok" else "red"
        st_text = "OK" if st == "ok" else "ERR"
        
        ts = req.get("timestamp", "")[-8:] if req.get("timestamp") else ""
        
        lines.append(
            f"[dim]{i+1}[/] {ts}  "
            f"[{t_color}]{t:.1f}s[/{t_color}]  "
            f"{pt}+{ct}  "
            f"[{pr_color}]{ch} ({pr:.0f}%)[/{pr_color}]  "
            f"[{st_color}]{st_text}[/{st_color}]"
        )
    
    return "\n".join(lines) if lines else "[dim]No requests yet[/]"


def render_adapters(adapters_data: Optional[Dict]) -> str:
    """渲染适配器状态面板"""
    if not adapters_data:
        return "[dim]Connecting...[/]"

    adapters = adapters_data.get("adapters", [])
    if not adapters:
        return "[dim]No adapters active[/]"

    lines = []
    for adp in adapters:
        name = adp.get("name", "?")
        routes = adp.get("routes", [])
        enabled = adp.get("enabled", True)

        # 名称 + 图标 + 状态
        emoji = "🔄" if name == "responses" else "🤖" if name == "anthropic" else "🔌"
        status_icon = "🟢" if enabled else "🔴"
        name_label = {"responses": "Codex (Responses API)", "anthropic": "Claude (Messages API)"}.get(name, name)

        if enabled:
            lines.append(f"[bold]{emoji} {status_icon} {name_label}[/bold]")
        else:
            lines.append(f"[dim]{emoji} {status_icon} {name_label} (disabled)[/dim]")

        # 路由
        for method, path in routes:
            color = "green" if enabled else "dim"
            lines.append(f"  [{color}]{method}[/{color}] [{color}]{path}[/{color}]")

        lines.append("")

    return "\n".join(lines) if lines else "[dim]No adapters active[/]"
    recent = metrics.get("recent_requests", []) if metrics else []
    
    if not recent:
        return "[dim]No data yet[/]"
    
    bar_width = 35
    hits = recent[-15:]
    bars = []
    
    for h in hits:
        hr = h.get("hit_rate", 0)
        filled = int(hr / 100 * bar_width)
        empty = bar_width - filled
        color = "bright_green" if hr >= 70 else "bright_yellow" if hr >= 30 else "bright_red"
        bar = "█" * filled + "░" * empty
        bars.append(f"[{color}]{bar}[/{color}] [{color}]{hr:5.1f}%[/{color}]")
    
    return "\n".join(bars)


def build_full_layout(metrics: Optional[Dict], adapters_data: Optional[Dict] = None) -> Layout:
    layout = Layout()
    layout.split(
        Layout(name="header", size=3),
        Layout(name="body"),
    )
    layout["body"].split_row(
        Layout(name="left", ratio=1),
        Layout(name="right", ratio=1),
    )
    layout["left"].split(
        Layout(Panel(render_stats(metrics), title="[bold]📊 Stats[/]", border_style="cyan", padding=(1,2)), name="stats"),
        Layout(Panel(render_hitrate_bars(metrics), title="[bold]📈 Hit Rate Trend[/]", border_style="magenta", padding=(1,2)), name="bar"),
    )
    layout["right"].split(
        Layout(Panel(render_recent(metrics), title="[bold]🕐 Recent Requests (last 10)[/]", border_style="yellow", padding=(1,2)), name="recent"),
        Layout(Panel(render_adapters(adapters_data), title="[bold]🔌 API Adapters[/]", border_style="green", padding=(1,2)), name="adapters"),
    )
    
    header_text = render_header(metrics)
    layout["header"].update(Panel(header_text, style="blue"))
    
    return layout


def main():
    console.clear()
    console.print("\n")
    
    art = r"""
     ____                                      _   _                   _
    / ___| _ __   ___  _ __  _   _ _ __   __ _| |_(_) ___  _ __   __| |
    \___ \| '_ \ / _ \| '_ \| | | | '_ \ / _` | __| |/ _ \| '_ \ / _` |
     ___) | |_) | (_) | | | | |_| | |_) | (_| | |_| | (_) | | | | (_| |
    |____/| .__/ \___/|_| |_|\__,_| .__/ \__,_|\__|_|\___/|_| |_|\__,_|
          |_|                     |_|
    """
    console.print(art, style="bold cyan")
    console.print(f"\n  [dim]Gateway:[/][green]{GATEWAY_URL}[/green]")
    console.print("  [dim]Press Ctrl+C to exit[/]\n")
    time.sleep(1.5)
    
    console.clear()
    
    with Live(console=console, refresh_per_second=4, screen=True) as live:
        while True:
            try:
                metrics = fetch_metrics()
                adapters_data = fetch_adapters()
                layout = build_full_layout(metrics, adapters_data)
                live.update(layout)
            except KeyboardInterrupt:
                break
            except Exception as e:
                live.update(Panel(f"[red]Error: {e}[/]", title="Error"))
            
            time.sleep(REFRESH_INTERVAL)


if __name__ == "__main__":
    main()
