# -*- coding: utf-8 -*-
"""
installed.py - 已安装软件枚举器
通过注册表 64/32 位卸载项 + UWP 应用，枚举全部已装软件（含系统自带），
提取图标/名称/版本/安装目录/发布者，并标记系统组件。
"""
from __future__ import annotations

import os
import re
from typing import Any

import sysutil

# 缓存
_CACHE: list[dict[str, Any]] | None = None

# PowerShell 枚举脚本：注册表卸载项 + UWP + 系统组件
_PS_ENUM = sysutil.PS_HEADER + r"""
$apps = New-Object System.Collections.ArrayList

# ---- 1) 注册表卸载项（64 位 + 32 位视图）----
$roots = @(
  @{Path='HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*'; View='machine'},
  @{Path='HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'; View='machine-32'},
  @{Path='HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*'; View='user'}
)
foreach ($r in $roots) {
  Get-ItemProperty $r.Path -ErrorAction SilentlyContinue | ForEach-Object {
    $display = [string]$_.DisplayName
    if (-not $display) { return }
    [void]$apps.Add(@{
      name        = $display
      version     = [string]$_.DisplayVersion
      publisher   = [string]$_.Publisher
      location    = [string]$_.InstallLocation
      icon        = [string]$_.DisplayIcon
      uninstall   = [string]$_.UninstallString
      quiet       = [string]$_.QuietUninstallString
      key         = [string]$_.PSPath
      source      = 'registry'
      view        = $r.View
      system      = [bool]($_.SystemComponent -eq 1)
      index       = [string]$_.ParentKeyName
    })
  }
}

# ---- 2) UWP / Store 应用 ----
if (Get-Command Get-AppxPackage -ErrorAction SilentlyContinue) {
  Get-AppxPackage -ErrorAction SilentlyContinue | ForEach-Object {
    $p = $_
    $loc = [string]$p.InstallLocation
    $disp = [string]$p.Name
    $logo = ''
    try {
      $mf = Get-AppxPackageManifest -Package $p.PackageFullName -ErrorAction SilentlyContinue
      if ($mf -and $mf.Package.Properties.DisplayName) {
        $dn = [string]$mf.Package.Properties.DisplayName
        if ($dn -and -not $dn.StartsWith('{')) { $disp = $dn }
      }
      if ($mf -and $mf.Package.Properties.Logo) { $logo = Join-Path $loc ([string]$mf.Package.Properties.Logo) }
    } catch {}
    [void]$apps.Add(@{
      name        = $disp
      version     = [string]$p.Version
      publisher   = [string]$p.Publisher
      location    = $loc
      icon        = ''
      logo        = $logo
      uninstall   = 'REMOVE-APPX:' + [string]$p.PackageFullName
      quiet       = ''
      key         = [string]$p.PackageFullName
      source      = 'appx'
      view        = 'appx'
      system      = $false
      index       = ''
    })
  }
}

ConvertTo-JsonCompat -Data @($apps)
"""


def _display_icon_path(display_icon: str, location: str) -> str:
    """从 DisplayIcon 解析出 exe/dll/ico 路径；DisplayIcon 可能是 'path,0' 形式。"""
    if not display_icon:
        return ""
    path = display_icon.split(",")[0].strip().strip('"')
    if path and path.lower().endswith((".exe", ".dll", ".ico")) and os.path.isfile(path):
        return path
    # 尝试在安装目录下拼一个 exe
    if location and os.path.isdir(location):
        for f in os.listdir(location):
            if f.lower().endswith(".exe"):
                return os.path.join(location, f)
    return ""


def _uninstaller_missing(uninstall: str, quiet: str, source: str) -> bool:
    """判断卸载器是否已不存在（软件已卸载但注册表项残留）。

    保守判断：只有明确解析出 .exe 路径且该路径不存在时才认定失效；
    msiexec /x {GUID}、UWP 等无法简单判断的一律返回 False，避免误伤。
    """
    cmd = (quiet or uninstall or "").strip()
    if not cmd or source == "appx" or cmd.startswith("REMOVE-APPX:"):
        return False
    low = cmd.lower()
    if "msiexec" in low:            # 按产品码卸载，路径不在命令里
        return False
    exe = ""
    # 1) 引号内以 .exe/.msi 结尾的标准卸载器路径
    m = re.search(r'"([^"]+\.(?:exe|msi))"', cmd, re.I)
    if m:
        exe = m.group(1)
    else:
        # 2) 引号内的绝对路径（含反斜杠）——畸形命令如 "...\Uninstall\ 即梦 AlexL"
        m = re.search(r'"([A-Za-z]:\\[^"]*\\[^"]*)"', cmd)
        if m:
            exe = m.group(1)
        else:
            # 3) 无引号的 exe 路径
            m = re.search(r'([A-Za-z]:\\[^\s"]+\.exe)', cmd, re.I)
            if m:
                exe = m.group(1)
    if not exe:
        return False
    return not os.path.isfile(exe)


def _dedupe(apps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按唯一标识去重（注册表 key / UWP PackageFullName）。"""
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for a in apps:
        key = (a.get("key") or "").strip().lower() or (a.get("name") or "").strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(a)
    return out


def enumerate_installed(force: bool = False) -> dict[str, Any]:
    """返回 {apps, count, error}。"""
    global _CACHE
    result: dict[str, Any] = {"apps": [], "count": 0, "error": ""}
    if _CACHE is not None and not force:
        result["apps"] = _CACHE
        result["count"] = len(_CACHE)
        return result

    raw = sysutil.ps_json(_PS_ENUM, timeout=120)
    if raw is None:
        result["error"] = "无法读取已安装软件（PowerShell 执行失败）"
        return result
    if isinstance(raw, dict):
        raw = [raw]
    apps: list[dict[str, Any]] = []
    icon_paths: list[str] = []  # 收集所有待提取图标的 exe 路径，批量处理
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        location = str(item.get("location") or "")
        uninstall = str(item.get("uninstall") or "")
        quiet = str(item.get("quiet") or "")
        source = str(item.get("source") or "registry")
        # 解析 DisplayIcon 候选路径（先不提取，统一批量）
        icon_path = _display_icon_path(str(item.get("icon") or ""), location)
        if icon_path:
            icon_paths.append(icon_path)
        apps.append({
            "stale": _uninstaller_missing(uninstall, quiet, source),
            "name": name,
            "version": str(item.get("version") or ""),
            "publisher": str(item.get("publisher") or ""),
            "location": location,
            "icon": "",
            "_icon_path": icon_path,
            "_logo": str(item.get("logo") or ""),
            "uninstall": uninstall,
            "quiet": quiet,
            "key": str(item.get("key") or ""),
            "source": source,
            "system": bool(item.get("system")),
            "updatable": bool(item.get("index")),
        })

    # 一次 PowerShell 调用批量提取所有 exe 图标
    icon_map = sysutil.exe_icons_base64(icon_paths)
    for a in apps:
        icon = icon_map.get(a.get("_icon_path") or "", "")
        # UWP 图标：exe 图标失败时，用 manifest 给的 logo 路径
        if not icon and a.get("source") == "appx" and a.get("location"):
            import base64
            logo = a.get("_logo") or ""
            location = a["location"]
            candidates = []
            if logo:
                candidates.append(logo if os.path.isabs(logo) else os.path.join(location, logo))
                base, ext = os.path.splitext(logo)
                candidates.append(os.path.join(location, base + ext))  # 去 scale
            for cand in candidates:
                try:
                    if os.path.isfile(cand):
                        with open(cand, "rb") as fh:
                            icon = "data:image/png;base64," + base64.b64encode(fh.read()).decode("ascii")
                        break
                except Exception:
                    pass
        a["icon"] = icon
        a.pop("_icon_path", None)
        a.pop("_logo", None)
    apps = _dedupe(apps)
    # 有图标的常规软件优先（首屏更友好），系统组件后置，其余按名称排序
    apps.sort(key=lambda a: (not a.get("icon"), a["system"], a["name"].lower()))
    _CACHE = apps
    result["apps"] = apps
    result["count"] = len(apps)
    return result


def clear_cache() -> None:
    global _CACHE
    _CACHE = None
