# adapters/__init__.py
"""API 格式适配器 — 将不同 LLM API 协议转为 DeepSeek Chat Completions"""

import logging
from typing import Dict, List, Optional, Type

from .base import BaseAdapter

logger = logging.getLogger(__name__)

# ── 适配器注册表 ──────────────────────────────────────────────
_registry: Dict[str, Type[BaseAdapter]] = {}


def register(name: str):
    """装饰器：注册适配器"""
    def wrapper(cls: Type[BaseAdapter]):
        _registry[name] = cls
        logger.debug(f"[Adapter] 已注册: {name}")
        return cls
    return wrapper


def get_adapter(name: str) -> Optional[Type[BaseAdapter]]:
    return _registry.get(name)


def list_adapters() -> List[str]:
    return list(_registry.keys())


def discover_adapters():
    """导入所有适配器模块以触发 @register 装饰器"""
    import importlib
    import pkgutil
    import deepseek_gateway.adapters as pkg

    for importer, modname, ispkg in pkgutil.iter_modules(pkg.__path__):
        if modname != "base" and not modname.startswith("_"):
            try:
                importlib.import_module(f"deepseek_gateway.adapters.{modname}")
                logger.info(f"[Adapter] 已加载: {modname}")
            except Exception as e:
                logger.warning(f"[Adapter] 加载 {modname} 失败: {e}")


__all__ = [
    "BaseAdapter",
    "register",
    "get_adapter",
    "list_adapters",
    "discover_adapters",
]
