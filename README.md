[![Hit Rate](https://img.shields.io/badge/Cache_Hit_Rate-99.9%25-brightgreen)](https://github.com/wangyuhao0507/deepseek-cache-gateway)
[![Cost Saving](https://img.shields.io/badge/Token_Cost-1/10_of_Original-1e88e5)](https://github.com/wangyuhao0507/deepseek-cache-gateway)
[![Runtime](https://img.shields.io/badge/TUI_Monitor-Included-4caf50)](https://github.com/wangyuhao0507/deepseek-cache-gateway)

# DeepSeek Cache Gateway

**L0/L1 Prefix Cache Optimizer for DeepSeek API with Real-time Monitor Dashboard**

[![Cache Hit Rate: 99.9%](https://img.shields.io/badge/Cache_Hit_Rate-99.9%25-brightgreen)](https://github.com/wangyuhao0507/deepseek-cache-gateway)
[![Token Cost: ~1/10 of Original](https://img.shields.io/badge/Token_Cost-1/10_of_Original-1e88e5)](https://github.com/wangyuhao0507/deepseek-cache-gateway)
[![TUI Monitor Included](https://img.shields.io/badge/TUI_Monitor-Included-4caf50)](https://github.com/wangyuhao0507/deepseek-cache-gateway)
[![Python 3.9+](https://img.shields.io/badge/python-3.9+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

## ✨ Features

- **OpenAI-Compatible API**: Drop-in replacement for `base_url` – just change one config line
- **L0/L1 Cache Reordering**: Automatically reorders messages to maximize DeepSeek prefix cache hit rates (99%+ hit rate in production)
- **Real-time TUI Dashboard**: Beautiful terminal UI showing cache statistics, hit rate trends, and request history
- **Auto Key Decryption**: Automatically decrypts API keys from QwenPaw configuration
- **Smart Format Conversion**: Handles both OpenAI format and AgentScope block format transparently
- **One-Click Launch**: Single script to start gateway + monitor panel
- **🔥 Cache Warmup**: Pre-heats cache on startup so the very first request already hits the cache
- **📄 Config File**: `config.yaml` with environment variable overrides
- **🔗 Hermes Integration**: One-command auto-link script (`link-hermes.py`)
- **🖥 `/v1/models` Endpoint**: Compatible with OpenAI clients that check available models

## 📊 Monitor Dashboard Preview

```
┌─────────────────────────────────────────────────────┐
│  DeepSeek Cache Gateway  v0.3.0 | 2026-05-18 11:30 │
│                                                     │
│  ┌─ 📊 Stats ───────────┐  ┌─ 📋 Recent Requests ─┐ │
│  │                      │  │                       │ │
│  │ Total Requests: 15   │  │ #  Time    Tokens Hit%│ │
│  │ Success: 14 / Err: 1 │  │ 1  11:30:1 82K 99.5% │ │
│  │ Avg Response: 2.94s  │  │ 2  11:29:5 81K 99.6% │ │
│  │ Recent Hit Rate: 69% │  │ 3  11:28:3 81K 99.8% │ │
│  │ Overall Hit Rate: 99%│  │ ...                   │ │
│  │ Prompt Tokens: 573K  │  │                       │ │
│  │ Cache Hit: 571K      │  │                       │ │
│  └──────────────────────┘  └───────────────────────┘ │
│  ┌─ 🎯 Hit Rate Trend ─────────────────────────────┐ │
│  │ ████████████████████████████████████░░░  99.5%  │ │
│  │ ████████████████████████████████████░░░░  99.6%  │ │
│  │ █████████████████████████████████████░░░  98.2%  │ │
│  └─────────────────────────────────────────────────┘ │
└─────────────────────────────────────────────────────┘
```

## 🚀 Quick Start

### Option 1: One-Click Launch (Windows)

```bash
# 1. Edit config.yaml with your API key
# 2. Double-click this file:
启动Gateway.bat
```

### Option 2: Command Line

```bash
# Install dependencies
pip install -e .

# Generate default config
python -m deepseek_gateway.launch --init-config

# Edit config.yaml → set your DEEPSEEK_API_KEY

# Launch with monitor dashboard
python -m deepseek_gateway.launch

# Launch with custom config
python -m deepseek_gateway.launch --config /path/to/config.yaml

# Gateway only (no monitor)
python -m deepseek_gateway.launch --no-monitor

# Custom port
python -m deepseek_gateway.launch --port 8081
```

### Option 3: Use as Library

```python
from deepseek_gateway.gateway import app, init_gateway
from deepseek_gateway.config import load_config
import uvicorn

cfg = load_config()
init_gateway(cfg)
uvicorn.run(app, host=cfg.host, port=cfg.port)
```

## 🔧 Configuration (v0.3.0+)

Configuration priority: **Environment variables > config.yaml > Defaults**

### config.yaml

```yaml
gateway:
  host: 0.0.0.0
  port: 8080

deepseek:
  api_key: "sk-your-key-here"          # DEEPSEEK_API_KEY env var also works
  api_url: "https://api.deepseek.com/v1/chat/completions"
  model: "deepseek-v4-flash"

monitor:
  sample_rate: 1.0                     # 0.0–1.0 sampling rate
  refresh_interval: 2.0                # TUI refresh interval (seconds)

warmup:
  enabled: true                        # Preheat cache on startup 🔥
  system_prompt: ""                    # Custom warmup prompt (empty = default)
  interval: 240                        # Auto-refresh interval (sec), 0 = off

daemon: false                          # Headless mode
```

### Environment Variables

| Variable | Override |
|----------|----------|
| `DEEPSEEK_API_KEY` | API key |
| `GATEWAY_PORT` | Listen port |
| `DEEPSEEK_API_URL` | Upstream URL |
| `MONITOR_SAMPLE_RATE` | Sampling rate |
| `WARMUP_ENABLED` | `true` / `false` |

## 🔥 Cache Warmup

The gateway can pre-heat DeepSeek's prefix cache on startup and keep it alive:

- **Startup warmup**: Sends a minimal request immediately when the gateway starts
- **Cache keepalive**: Refreshes the cache every `warmup_interval` seconds (default: 4 min)
- **Effect**: Even the **first real request** gets ~70% cache hit rate instead of 0%

## 🔗 Hermes Integration

One command to link Hermes to the gateway:

```bash
# Auto-detect Hermes config and point DeepSeek provider to gateway
python link-hermes.py

# Preview changes without modifying
python link-hermes.py --dry-run

# Restore from backup
python link-hermes.py --restore

# Check status
python link-hermes.py --status
```

## 🏗️ Architecture

```
┌─────────────┐     ┌──────────────────────┐     ┌─────────────────┐
│  Hermes /   │────▶│  Cache Gateway       │────▶│   DeepSeek API  │
│  Client     │◀────│  :8080               │◀────│                 │
└─────────────┘     └──────────────────────┘     └─────────────────┘
                          │
                          ▼
                   ┌─────────────┐
                   │ TUI Monitor │
                   │  /metrics   │
                   └─────────────┘
```

### L0/L1 Cache Reordering Strategy

The gateway optimizes message order to maximize prefix cache hits:

- **L0 Layer (Stable Prefix)**: System messages + tool definitions → placed first, never changes
- **L1 Layer (Dynamic History)**: User/assistant conversation → ordered by relevance

**Before Reordering:**
```
[
  {"role": "user", "content": "What's 2+2?"},
  {"role": "assistant", "content": "4"},
  {"role": "system", "content": "You are a helpful assistant"},  ← Unstable!
  {"role": "user", "content": "What's 3+3?"}
]
```

**After Reordering:**
```
[
  {"role": "system", "content": "You are a helpful assistant"},  ← Stable L0
  {"role": "user", "content": "What's 2+2?"},
  {"role": "assistant", "content": "4"},
  {"role": "user", "content": "What's 3+3?"}
]
```

This ensures the system prompt (which is usually large and expensive) is always cached!

## 📁 Project Structure

```
deepseek-cache-gateway/
├── config.yaml                      # Configuration file
├── link-hermes.py                   # One-command Hermes integration
├── 启动Gateway.bat                  # Windows one-click launcher
├── deepseek_gateway/
│   ├── __init__.py                  # Version: 0.3.0
│   ├── config.py                    # Configuration loader (NEW)
│   ├── gateway.py                   # Core: FastAPI server + cache warmup
│   ├── monitor.py                   # Rich TUI dashboard
│   ├── launch.py                    # Unified launcher (auto-cleanup)
│   ├── reorder.py                   # L0/L1 cache optimization algorithm
│   └── cli.py                       # CLI entry point
├── start_gateway.py                 # Smart starter (decrypts API keys)
├── diagnose_gateway.py              # Diagnostic test tool
├── verify_reorder.py                # Reorder verification tool
├── pyproject.toml                   # Package configuration
└── README.md                        # This file
```

## 🔌 Integration with QwenPaw

1. Edit provider config: `~/.qwenpaw.secret/providers/custom/cache-opt.json`
2. Set `"base_url": "http://localhost:8080/v1"`
3. Set `"require_api_key": false`
4. Select model: `deepseek-v4-flash` or any DeepSeek model
5. Start gateway, then use QwenPaw normally!

## 📈 Real-world Results

Tested with system prompts of 300+ tokens:

| Metric | Without Warmup | With Warmup 🔥 |
|--------|---------------|----------------|
| **1st Request Hit Rate** | 0% | **~70%** |
| **Subsequent Hit Rate** | ~70% | **~70%** |
| **Tokens Saved** | ~70% | **~70%** |
| **Avg Response Time** | 2.94s | **< 1s** |

## 🛠️ Development

```bash
# Clone the repo
git clone https://github.com/wangyuhao0507/deepseek-cache-gateway.git
cd deepseek-cache-gateway

# Install in development mode
pip install -e ".[dev,monitor]"

# Generate default config
python -m deepseek_gateway.launch --init-config

# Start with debug logging
python -m deepseek_gateway.launch --log-level DEBUG
```

## 🧪 Testing

```bash
# Run diagnostics against running gateway
python diagnose_gateway.py

# Verify L0/L1 reordering logic
python verify_reorder.py

# Link to Hermes (dry run)
python link-hermes.py --dry-run
```

## 🤝 Contributing

Contributions are welcome! Please feel free to submit issues and pull requests.

1. Fork the repository
2. Create your feature branch (`git checkout -b feature/amazing-feature`)
3. Commit your changes (`git commit -m 'Add amazing feature'`)
4. Push to the branch (`git push origin feature/amazing-feature`)
5. Open a Pull Request

## 📄 License

MIT License – see [LICENSE](LICENSE) file for details.

## ⚠️ Disclaimer

This project is not affiliated with DeepSeek or QwenPaw. It's an independent open-source optimization tool.

## 🙏 Acknowledgements

本项目在核心思路上受到 [reasonix](https://github.com/esengine/reasonix) 的 **Cache-First Loop** 理论启发，但实现完全独立（Python + FastAPI），并非 Reasonix 的 Fork 或直接修改版本。

---

**Made with ❤️ by wangyuhao0507**
