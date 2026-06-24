#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
link-hermes.py — 一键将 Hermes 连接到 DeepSeek Cache Gateway

使用方法:
    python link-hermes.py                          # 自动检测并链接
    python link-hermes.py --dry-run                # 预览变更，不修改
    python link-hermes.py --restore                # 恢复原始配置
    python link-hermes.py --unlink                 # 断开网关连接
"""

import os
import sys
import json
import shutil
from pathlib import Path
from typing import Optional, Dict, Any

# ── 搜索路径 ────────────────────────────────────────────────
HERMES_CONFIG_PATHS = [
    Path.home() / ".hermes" / "config.yaml",
    Path.home() / ".config" / "hermes" / "config.yaml",
    Path("D:/AI/hermes/hermes_config/config.yaml"),
]

GATEWAY_PORT = 8080
BACKUP_SUFFIX = ".bak.link-hermes"


def find_hermes_config() -> Optional[Path]:
    """查找 Hermes 配置文件"""
    for p in HERMES_CONFIG_PATHS:
        if p.exists():
            return p
    return None


def parse_yaml(path: Path) -> Dict[str, Any]:
    """安全的 YAML 解析，不用第三方库的纯文本初步解析"""
    import yaml
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def write_yaml(path: Path, data: Dict[str, Any]):
    import yaml
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump(data, f, allow_unicode=True, default_flow_style=False, sort_keys=False)


def find_deepseek_provider(config: Dict) -> Optional[tuple]:
    """
    在 Hermes config 中查找 DeepSeek provider。
    返回 (section_key, provider_data) 或 None。
    """
    # 检查顶层 provider
    providers = config.get("providers", {})
    for name, p in providers.items():
        if isinstance(p, dict):
            base_url = str(p.get("base_url", "")).lower()
            if "deepseek" in base_url or "deepseek" in name.lower():
                return ("providers", name, p)

    # 检查 llm.provider
    llm = config.get("llm", {})
    if isinstance(llm, dict):
        prov_name = llm.get("provider", "")
        if prov_name and prov_name in providers:
            p = providers[prov_name]
            return ("providers", prov_name, p)

    # 检查 model.provider
    model = config.get("model", {})
    prov_name = model.get("provider", "")
    if prov_name and prov_name in providers:
        p = providers[prov_name]
        return ("providers", prov_name, p)

    return None


def link_gateway(config_path: Path, dry_run: bool = False) -> bool:
    """修改 Hermes 配置，将 DeepSeek base_url 指向网关"""
    import yaml

    print(f"\n🔍 找到 Hermes 配置: {config_path}")

    # 备份
    backup_path = config_path.with_suffix(config_path.suffix + BACKUP_SUFFIX)
    if not backup_path.exists():
        if dry_run:
            print(f"   📦 [模拟] 将备份到: {backup_path}")
        else:
            shutil.copy2(config_path, backup_path)
            print(f"   📦 已备份: {backup_path}")
    else:
        print(f"   📦 备份已存在: {backup_path}")

    data = parse_yaml(config_path)

    # 查找 DeepSeek provider
    result = find_deepseek_provider(data)
    if not result:
        print("\n❌ 未找到 DeepSeek provider 配置")
        print("   请确保 Hermes 配置中包含 DeepSeek 的 provider 定义")
        return False

    section, name, provider = result
    old_url = provider.get("base_url", "")
    new_url = f"http://localhost:{GATEWAY_PORT}/v1"

    print(f"\n📋  DeepSeek Provider: '{name}'")
    print(f"   原始 base_url: {old_url}")
    print(f"   新   base_url: {new_url}")

    if dry_run:
        print("\n   [模拟] 以上变更将被应用 ✅")
        return True

    # 保存原始 URL（用于恢复）
    provider["_original_base_url"] = old_url
    provider["base_url"] = new_url
    provider["require_api_key"] = False  # 网关不需要客户端传 key

    write_yaml(config_path, data)
    print("\n✅  Hermes 配置已更新！")
    print(f"   现在启动网关后，Hermes 的 DeepSeek 请求将自动走缓存优化通道")
    return True


def restore_config(config_path: Path, dry_run: bool = False) -> bool:
    """从备份恢复原始配置"""
    backup_path = config_path.with_suffix(config_path.suffix + BACKUP_SUFFIX)
    if not backup_path.exists():
        print(f"\n❌ 未找到备份文件: {backup_path}")
        return False

    if dry_run:
        print(f"\n   [模拟] 将从 {backup_path} 恢复 {config_path}")
        return True

    shutil.copy2(backup_path, config_path)
    print(f"\n✅ 已从备份恢复: {backup_path} → {config_path}")
    return True


def unlink_gateway(config_path: Path, dry_run: bool = False) -> bool:
    """断开网关连接，恢复原始 base_url"""
    import yaml

    print(f"\n🔍 检查配置: {config_path}")

    data = parse_yaml(config_path)

    # 查找所有设置了 _original_base_url 的 provider
    providers = data.get("providers", {})
    found = False
    for name, provider in providers.items():
        if isinstance(provider, dict) and "_original_base_url" in provider:
            old_url = provider.pop("_original_base_url")
            provider["base_url"] = old_url

            if "require_api_key" in provider and provider.get("require_api_key") is False:
                del provider["require_api_key"]

            if dry_run:
                print(f"   [模拟] provider '{name}': base_url 恢复为 {old_url}")
            else:
                print(f"   ✅ provider '{name}': base_url 恢复为 {old_url}")
            found = True

    if not found:
        print("\n   ℹ️  未找到需要恢复的网关配置")

    if not dry_run and found:
        write_yaml(config_path, data)
        print("\n✅ 网关连接已断开，配置已恢复")

    return True


def print_status(config_path: Optional[Path]) -> bool:
    """显示当前配置状态"""
    if not config_path or not config_path.exists():
        print("\n❌ 未找到 Hermes 配置文件")
        return False

    import yaml
    data = parse_yaml(config_path)

    providers = data.get("providers", {})
    linked = False
    for name, provider in providers.items():
        if isinstance(provider, dict):
            base_url = provider.get("base_url", "")
            original = provider.get("_original_base_url")
            if "localhost" in base_url and str(GATEWAY_PORT) in base_url:
                linked = True
                print(f"\n🔗  '{name}': → {base_url} (原始: {original or '?', '未记录'})")

    if not linked:
        print("\n🔌  未检测到网关链接。运行 python link-hermes.py 进行链接。")

    return linked


def main():
    import argparse

    parser = argparse.ArgumentParser(
        description="一键将 Hermes 连接到 DeepSeek Cache Gateway",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python link-hermes.py              # 自动检测并链接
  python link-hermes.py --dry-run    # 预览变更
  python link-hermes.py --restore    # 从备份恢复
  python link-hermes.py --unlink     # 断开链接（保留备份）
  python link-hermes.py --status     # 查看状态
        """
    )
    parser.add_argument("--dry-run", action="store_true", help="预览模式，不实际修改")
    parser.add_argument("--restore", action="store_true", help="从备份恢复原始配置")
    parser.add_argument("--unlink", action="store_true", help="断开网关链接")
    parser.add_argument("--status", action="store_true", help="查看配置状态")

    args = parser.parse_args()

    config_path = find_hermes_config()

    if args.status:
        return print_status(config_path)

    if not config_path:
        print("❌ 未找到 Hermes 配置文件")
        print("   扫描路径:")
        for p in HERMES_CONFIG_PATHS:
            print(f"     - {p}")
        return False

    if args.restore:
        return restore_config(config_path, args.dry_run)

    if args.unlink:
        return unlink_gateway(config_path, args.dry_run)

    return link_gateway(config_path, args.dry_run)


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
