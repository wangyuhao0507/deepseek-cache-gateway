# config.py
"""配置加载模块 — 支持 config.yaml > 环境变量 > 默认值 三级优先级"""

import os
import json
import logging
from pathlib import Path
from typing import Dict, Any, Optional, List
from dataclasses import dataclass, field, asdict

logger = logging.getLogger(__name__)

DEFAULT_CONFIG_PATH = Path(__file__).parent.parent / "config.yaml"

# ── 搜索路径 ──────────────────────────────────────────────
SEARCH_PATHS = [
    Path.cwd() / "config.yaml",
    Path.cwd() / "config.yml",
    Path.home() / ".deepseek-gateway" / "config.yaml",
    Path(__file__).parent.parent / "config.yaml",
]


@dataclass
class GatewayConfig:
    """统一配置数据结构"""
    # Gateway
    host: str = "0.0.0.0"
    port: int = 8080

    # DeepSeek API
    api_key: str = ""
    api_url: str = "https://api.deepseek.com/v1/chat/completions"
    model: str = "deepseek-v4-flash"

    # Monitor
    sample_rate: float = 1.0
    refresh_interval: float = 2.0

    # Cache warmup
    warmup_enabled: bool = True
    warmup_system_prompt: str = ""
    warmup_interval: int = 240          # 秒，自动刷新间隔，0=不刷新

    # Daemon (Windows: 隐藏窗口, Linux: 后台进程)
    daemon: bool = False

    # Router
    router_enabled: bool = True
    router_default_model: str = "deepseek-v4-flash"
    router_fallback_on_cooldown: bool = True
    router_fallback_on_rate_limit: bool = True
    router_models: list = field(default_factory=list)
    router_rules: list = field(default_factory=list)

    # Adapters (API 格式转换)
    adapter_responses_enabled: bool = True
    """启用 Responses API 适配器 (/v1/responses)，供 Codex 使用"""
    adapter_anthropic_enabled: bool = True
    """启用 Anthropic Messages 适配器 (/v1/messages)，供 Claude 客户端使用"""

    @classmethod
    def default(cls) -> "GatewayConfig":
        return cls()


def _merge_env(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """环境变量覆盖（优先于 config.yaml）"""
    env_map = {
        "GATEWAY_HOST":       ("host", str),
        "GATEWAY_PORT":       ("port", int),
        "DEEPSEEK_API_KEY":   ("api_key", str),
        "DEEPSEEK_API_URL":   ("api_url", str),
        "DEEPSEEK_MODEL":     ("model", str),
        "MONITOR_SAMPLE_RATE": ("sample_rate", float),
        "MONITOR_REFRESH":    ("refresh_interval", float),
        "WARMUP_ENABLED":     ("warmup_enabled", lambda v: v.lower() in ("1", "true", "yes")),
        "WARMUP_INTERVAL":    ("warmup_interval", int),
        "ROUTER_ENABLED":     ("router_enabled", lambda v: v.lower() in ("1", "true", "yes")),
        "ROUTER_DEFAULT_MODEL": ("router_default_model", str),
        "ADAPTER_RESPONSES_ENABLED": ("adapter_responses_enabled", lambda v: v.lower() in ("1", "true", "yes")),
        "ADAPTER_ANTHROPIC_ENABLED": ("adapter_anthropic_enabled", lambda v: v.lower() in ("1", "true", "yes")),
    }
    for env_key, (cfg_key, cast_fn) in env_map.items():
        val = os.environ.get(env_key)
        if val is not None:
            try:
                cfg[cfg_key] = cast_fn(val)
            except Exception as e:
                logger.warning(f"环境变量 {env_key}={val} 解析失败: {e}")
    return cfg


def load_config(path: Optional[str] = None) -> GatewayConfig:
    """
    加载配置，优先级：
      1. config.yaml 文件（如果指定 path 则用指定路径，否则按 SEARCH_PATHS 查找）
      2. 环境变量（覆盖 yaml 中的值）
      3. 代码默认值

    Args:
        path: 显式指定的配置文件路径，None 则自动搜索

    Returns:
        GatewayConfig 实例
    """
    cfg_dict: Dict[str, Any] = {}

    # ── 1. 搜索配置文件 ──────────────────────────────────
    found_path = None
    if path:
        found_path = Path(path)
    else:
        for p in SEARCH_PATHS:
            if p.exists():
                found_path = p
                break

    router_raw: Dict[str, Any] = {}
    adapters_raw: Dict[str, Any] = {}

    if found_path and found_path.exists():
        try:
            import yaml
            with open(found_path, "r", encoding="utf-8") as f:
                file_cfg = yaml.safe_load(f) or {}
            # 先取出 router / adapters 块（不参与展平）
            router_raw = file_cfg.pop("router", {})
            adapters_raw = file_cfg.pop("adapters", {})

            # 展平其余嵌套 dict → 扁平 key
            for section, values in file_cfg.items():
                if isinstance(values, dict):
                    for k, v in values.items():
                        cfg_dict[k] = v
                elif isinstance(values, list):
                    cfg_dict[section] = values
                else:
                    cfg_dict[section] = values
            logger.info(f"已加载配置文件: {found_path}")
        except ImportError:
            logger.warning("缺少 PyYAML，跳过配置文件。运行: pip install pyyaml")
        except Exception as e:
            logger.warning(f"配置文件加载失败: {e}")
    else:
        logger.info("未找到配置文件，使用默认配置")

    # ── 2. 环境变量覆盖 ──────────────────────────────────
    cfg_dict = _merge_env(cfg_dict)

    # ── 3. 将嵌套的 router 配置映射到扁平字段 ─────────────
    if isinstance(router_raw, dict):
        for k, v in router_raw.items():
            cfg_dict[f"router_{k}"] = v

    # ── 3b. 将嵌套的 adapters 配置映射到扁平字段 ──────────
    if isinstance(adapters_raw, dict):
        for k, v in adapters_raw.items():
            cfg_dict[f"adapter_{k}"] = v

    # ── 4. 合并到 dataclass ────────────────────────────────
    defaults = asdict(GatewayConfig.default())
    merged = {**defaults, **cfg_dict}
    # 只保留 dataclass 中定义的字段
    valid_keys = set(defaults.keys())
    merged = {k: v for k, v in merged.items() if k in valid_keys}

    return GatewayConfig(**merged)


def write_default_config(path: Optional[Path] = None) -> Path:
    """写出默认配置文件"""
    if path is None:
        path = DEFAULT_CONFIG_PATH

    content = f"""# DeepSeek Cache Gateway 配置文件
# 优先级: 环境变量 > 本文件 > 代码默认值

gateway:
  host: 0.0.0.0
  port: 8080

deepseek:
  api_key: ""                        # 也可通过 DEEPSEEK_API_KEY 环境变量设置
  api_url: "https://api.deepseek.com/v1/chat/completions"
  model: "deepseek-v4-flash"

monitor:
  sample_rate: 1.0                   # 0.0 ~ 1.0，采样率
  refresh_interval: 2.0              # TUI 刷新间隔(秒)

warmup:
  enabled: true                      # 启动时预热缓存
  system_prompt: ""                  # 预热用的 system prompt（空=关闭预热增强）
  interval: 240                      # 自动刷新间隔(秒)，0=不刷新

daemon: false                        # 后台运行模式
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    logger.info(f"默认配置文件已生成: {path}")
    return path
