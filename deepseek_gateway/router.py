# router.py
"""智能路由引擎 — 根据请求内容自动分发到 Flash / Pro"""

import re
import time
import json
import logging
import threading
from typing import List, Dict, Any, Optional, Set
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


# ── 数据结构 ────────────────────────────────────────────────

@dataclass
class ModelDeployment:
    """单个模型部署的定义"""
    name: str               # 对外暴露的模型名（别名）
    model: str              # 实际调用的模型名
    tier: str = "fast"      # fast / pro
    rpm: int = 0            # 每分钟请求限制，0=不限制
    cooldown_time: int = 30  # 失败冷却时间(秒)
    api_key: str = ""        # 可选，独立 API Key
    api_url: str = ""        # 可选，独立 API 地址


@dataclass
class RoutingRule:
    """路由规则"""
    name: str = ""
    route_to: str = ""          # 目标模型名
    action: str = "route"       # route / passthrough / block

    # When 条件（全部为空则匹配所有）
    model: str = ""              # 特定模型名
    has_tools: Optional[bool] = None
    no_tools: Optional[bool] = None
    min_prompt_tokens: int = 0
    max_prompt_tokens: int = 0
    keywords: List[str] = field(default_factory=list)


@dataclass
class RouterConfig:
    """路由配置"""
    enabled: bool = True
    default_model: str = "deepseek-v4-flash"
    models: List[ModelDeployment] = field(default_factory=list)
    rules: List[RoutingRule] = field(default_factory=list)
    fallback_on_cooldown: bool = True
    fallback_on_rate_limit: bool = True


# ── Cooldown 跟踪器 ─────────────────────────────────────────

class CooldownTracker:
    """线程安全的模型冷却跟踪器"""

    def __init__(self):
        self._lock = threading.Lock()
        self._cooldowns: Dict[str, float] = {}  # model_name → 解冻时间戳
        self._failures: Dict[str, list] = {}     # model_name → 失败时间列表

    def record_failure(self, model_name: str, cooldown_time: int = 30):
        """记录一次失败，触发冷却"""
        with self._lock:
            until = time.time() + cooldown_time
            self._cooldowns[model_name] = until
            if model_name not in self._failures:
                self._failures[model_name] = []
            self._failures[model_name].append(time.time())
            # 只保留最近5分钟内的失败记录
            cutoff = time.time() - 300
            self._failures[model_name] = [
                t for t in self._failures[model_name] if t > cutoff
            ]
            logger.warning(
                f"[Router] {model_name} 进入冷却 {cooldown_time}s, "
                f"最近失败 {len(self._failures[model_name])} 次"
            )

    def is_on_cooldown(self, model_name: str) -> bool:
        """检查模型是否在冷却中"""
        with self._lock:
            expiry = self._cooldowns.get(model_name, 0)
            if expiry > time.time():
                remaining = expiry - time.time()
                logger.debug(f"[Router] {model_name} 冷却中 (剩余 {remaining:.0f}s)")
                return True
            if model_name in self._cooldowns:
                del self._cooldowns[model_name]
            return False

    def failure_count(self, model_name: str, window: int = 300) -> int:
        """最近 window 秒内的失败次数"""
        with self._lock:
            cutoff = time.time() - window
            fails = self._failures.get(model_name, [])
            return len([t for t in fails if t > cutoff])

    def active_cooldowns(self) -> Dict[str, float]:
        """返回当前所有冷却中的模型及其剩余秒数"""
        with self._lock:
            now = time.time()
            result = {}
            for name, expiry in list(self._cooldowns.items()):
                remaining = expiry - now
                if remaining > 0:
                    result[name] = round(remaining, 1)
                else:
                    del self._cooldowns[name]
            return result


# ── RPM 限制器 ─────────────────────────────────────────────

class RateLimiter:
    """每分钟请求数限制器"""

    def __init__(self):
        self._lock = threading.Lock()
        self._windows: Dict[str, list] = {}  # model_name → 时间戳列表

    def check(self, model_name: str, rpm_limit: int) -> bool:
        """检查是否超过 RPM 限制，True=允许请求"""
        if rpm_limit <= 0:
            return True

        with self._lock:
            now = time.time()
            cutoff = now - 60

            if model_name not in self._windows:
                self._windows[model_name] = []

            # 清理旧记录
            self._windows[model_name] = [
                t for t in self._windows[model_name] if t > cutoff
            ]

            # 检查限制
            if len(self._windows[model_name]) >= rpm_limit:
                logger.debug(f"[Router] {model_name} 达 RPM 上限 ({rpm_limit})")
                return False

            self._windows[model_name].append(now)
            return True

    def usage(self, model_name: str) -> int:
        """最近1分钟内的请求数"""
        with self._lock:
            cutoff = time.time() - 60
            return len([t for t in self._windows.get(model_name, []) if t > cutoff])


# ── 路由引擎 ────────────────────────────────────────────────

class RouterEngine:
    """智能路由引擎 — 核心"""

    def __init__(self, config: RouterConfig):
        self.config = config
        self.cooldown = CooldownTracker()
        self.ratelimit = RateLimiter()

        # 构建模型索引
        self._models_by_name: Dict[str, ModelDeployment] = {}
        for m in config.models:
            self._models_by_name[m.name] = m

    def route(self, request_body: Dict[str, Any]) -> str:
        """
        根据请求内容 + 路由规则，决定发往哪个模型。

        Args:
            request_body: 完整的请求体（含 messages, tools, model 等）

        Returns:
            目标模型名（如 deepseek-v4-flash / deepseek-v4-pro）
        """
        if not self.config.enabled:
            return self.config.default_model

        messages = request_body.get("messages", [])
        tools = request_body.get("tools")
        client_model = request_body.get("model", "")

        # 提取请求特征
        features = self._extract_features(messages, tools, client_model)

        # 逐条匹配规则
        matched_rule = self._match_rule(features)
        target = self.config.default_model

        if matched_rule:
            if matched_rule.action == "block":
                logger.warning(f"[Router] 规则 '{matched_rule.name}' 阻止了请求")
                return "__blocked__"
            elif matched_rule.action == "passthrough":
                # 客户端指定的模型名，直接透传
                target = self._resolve_model(client_model) or target
                logger.info(f"[Router] 透传 → {target}")
            elif matched_rule.route_to:
                target = matched_rule.route_to
                logger.info(f"[Router] 规则 '{matched_rule.name}' → {target}")

        # 检查目标模型是否可用
        final = self._ensure_available(target, features)

        if final != target:
            logger.info(f"[Router] {target} 不可用, fallback → {final}")

        return final

    def report_success(self, model_name: str):
        """报告一次成功请求（用于解除冷却）"""
        pass  # 失败自动冷却，成功不需要解除

    def report_failure(self, model_name: str):
        """报告一次失败请求（触发冷却）"""
        deployment = self._models_by_name.get(model_name)
        cd_time = deployment.cooldown_time if deployment else 30
        self.cooldown.record_failure(model_name, cd_time)

    def active_cooldowns(self) -> Dict[str, float]:
        """获取当前冷却状态"""
        return self.cooldown.active_cooldowns()

    def rate_usage(self, model_name: str) -> int:
        """获取模型当前 RPM 用量"""
        return self.ratelimit.usage(model_name)

    # ── 内部方法 ──────────────────────────────────────────

    def _extract_features(self, messages: List[Dict], tools: Optional[list],
                          client_model: str) -> Dict[str, Any]:
        """从请求中提取特征用于路由决策"""
        msg_text = ""
        tool_count = 0
        total_tokens_est = 0

        for msg in messages:
            content = msg.get("content", "")
            if isinstance(content, str):
                msg_text += content + "\n"
                total_tokens_est += len(content) // 2  # 粗略估计
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "text":
                        txt = part.get("text", "")
                        msg_text += txt + "\n"
                        total_tokens_est += len(txt) // 2

            if msg.get("role") == "tool":
                tool_count += 1
            if msg.get("tool_calls"):
                tool_count += len(msg["tool_calls"])

        return {
            "full_text": msg_text,
            "est_tokens": max(total_tokens_est, 1),
            "tool_count": tool_count,
            "has_tools": bool(tools) or tool_count > 0,
            "client_model": client_model,
            "message_count": len(messages),
        }

    def _match_rule(self, features: Dict[str, Any]) -> Optional[RoutingRule]:
        """按顺序匹配路由规则，返回第一个匹配的"""
        for rule in self.config.rules:
            if self._rule_matches(rule, features):
                return rule
        return None

    def _rule_matches(self, rule: RoutingRule, features: Dict[str, Any]) -> bool:
        """判断单条规则是否匹配"""
        # 模型名匹配
        if rule.model:
            client = features.get("client_model", "")
            if client and client != rule.model:
                return False

        # 工具调用
        if rule.has_tools is True and not features.get("has_tools"):
            return False
        if rule.no_tools is True and features.get("has_tools"):
            return False

        # Token 范围
        tokens = features.get("est_tokens", 0)
        if rule.min_prompt_tokens > 0 and tokens < rule.min_prompt_tokens:
            return False
        if rule.max_prompt_tokens > 0 and tokens > rule.max_prompt_tokens:
            return False

        # 关键词匹配
        if rule.keywords:
            text = features.get("full_text", "").lower()
            found = any(kw.lower() in text for kw in rule.keywords)
            if not found:
                return False

        return True

    def _resolve_model(self, name: str) -> Optional[str]:
        """解析模型别名 → 实际部署名"""
        if not name:
            return None
        # 直接匹配部署名
        if name in self._models_by_name:
            return name
        return None

    def _ensure_available(self, model_name: str, features: Dict) -> str:
        """确保目标模型可用，否则 fallback"""
        deployment = self._models_by_name.get(model_name)

        # 检查冷却
        if self.config.fallback_on_cooldown and self.cooldown.is_on_cooldown(model_name):
            fallback = self._find_fallback(model_name)
            if fallback:
                return fallback

        # 检查 RPM
        rpm_limit = deployment.rpm if deployment else 0
        if self.config.fallback_on_rate_limit and rpm_limit > 0:
            if not self.ratelimit.check(model_name, rpm_limit):
                fallback = self._find_fallback(model_name)
                if fallback:
                    return fallback

        # 记录 RPM（允许请求）
        if deployment and deployment.rpm > 0:
            self.ratelimit.check(model_name, deployment.rpm)

        return model_name

    def _find_fallback(self, model_name: str) -> Optional[str]:
        """查找 fallback 模型（同 tier 优先，否则跨 tier）"""
        deployment = self._models_by_name.get(model_name)
        if not deployment:
            return None

        target_tier = "fast" if deployment.tier == "pro" else "pro"

        # 先找同 tier 的
        for name, dep in self._models_by_name.items():
            if name != model_name and dep.tier == deployment.tier:
                if not self.cooldown.is_on_cooldown(name):
                    return name

        # 再找另一个 tier
        for name, dep in self._models_by_name.items():
            if name != model_name:
                if not self.cooldown.is_on_cooldown(name):
                    return name

        return None


# ── 工厂函数 ────────────────────────────────────────────────

def router_from_config(cfg_dict: Dict[str, Any]) -> RouterEngine:
    """
    从配置 dict 构建路由引擎。
    cfg_dict 是 config.yaml 中 router: 下的内容。
    """
    if not cfg_dict or not cfg_dict.get("enabled", True):
        return RouterEngine(RouterConfig(enabled=False))

    models = []
    for m in cfg_dict.get("models", []):
        models.append(ModelDeployment(
            name=m.get("name", ""),
            model=m.get("model", m.get("name", "")),
            tier=m.get("tier", "fast"),
            rpm=m.get("rpm", 0),
            cooldown_time=m.get("cooldown_time", 30),
            api_key=m.get("api_key", ""),
            api_url=m.get("api_url", ""),
        ))

    rules = []
    for r in cfg_dict.get("rules", []):
        when = r.get("when", {})
        rules.append(RoutingRule(
            name=r.get("name", ""),
            route_to=r.get("route_to", ""),
            action=r.get("action", "route"),
            model=when.get("model", ""),
            has_tools=when.get("has_tools"),
            no_tools=when.get("no_tools"),
            min_prompt_tokens=when.get("min_prompt_tokens", 0),
            max_prompt_tokens=when.get("max_prompt_tokens", 0),
            keywords=when.get("keywords", []),
        ))

    config = RouterConfig(
        enabled=cfg_dict.get("enabled", True),
        default_model=cfg_dict.get("default_model", "deepseek-v4-flash"),
        models=models,
        rules=rules,
        fallback_on_cooldown=cfg_dict.get("fallback_on_cooldown", True),
        fallback_on_rate_limit=cfg_dict.get("fallback_on_rate_limit", True),
    )

    return RouterEngine(config)
