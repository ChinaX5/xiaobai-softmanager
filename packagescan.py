# -*- coding: utf-8 -*-
"""
packagescan.py - 离线安装包扫描器
扫描指定目录下的 exe/msi，提取图标、名称、版本、简介、大小，按文件夹自动分类。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import sysutil

# 缓存：路径 -> 扫描结果（避免每次请求都提取图标，耗时）
_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}

# 补全信息持久化：key = 安装包绝对路径，value = 补全字段
_ENRICH_PATH = os.path.join(sysutil.app_base_dir(), "enrichment.json")
_ENRICH_CACHE: dict[str, dict[str, Any]] | None = None


def _load_enrich() -> dict[str, dict[str, Any]]:
    """读取已保存的补全信息（仅首次读取，之后用缓存）。"""
    global _ENRICH_CACHE
    if _ENRICH_CACHE is not None:
        return _ENRICH_CACHE
    data: dict[str, dict[str, Any]] = {}
    try:
        if os.path.isfile(_ENRICH_PATH):
            raw = json.loads(Path(_ENRICH_PATH).read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = raw
    except Exception:
        data = {}
    _ENRICH_CACHE = data
    return data


def save_enrichment(path: str, fields: dict[str, Any]) -> None:
    """保存某个安装包的补全字段；下次扫描自动回填，无需重复联网。"""
    if not path or not isinstance(fields, dict):
        return
    data = dict(_load_enrich())
    merged = dict(data.get(path, {}))
    for k, v in fields.items():
        if v not in (None, ""):
            merged[k] = v
    data[path] = merged
    try:
        Path(_ENRICH_PATH).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    _ENRICH_CACHE = data
    # 扫描缓存里的对应包也要更新，前端无需强制重扫即可看到
    for directory, (mtime, pkgs) in list(_CACHE.items()):
        changed = False
        for p in pkgs:
            if p.get("path") == path:
                for k, v in merged.items():
                    p[k] = v
                changed = True
        if changed:
            _CACHE[directory] = (mtime, pkgs)

# 常见安装包文件名前缀/后缀，用于兜底推断软件名
_EXE_SUFFIX = re.compile(r"[-_\s]*(v?\d+(\.\d+){1,3})?[-_\s]*(x64|x86|64bit|32bit|setup|installer|install|portable|cn|zh|multilang|full|Lite)?$", re.I)


def _infer_name(filename: str) -> str:
    """从文件名兜底推断软件名。"""
    stem = Path(filename).stem
    name = _EXE_SUFFIX.sub("", stem).strip(" -_")
    return name or stem


def _classify(folder: str, name: str) -> str:
    """按所在文件夹分类；文件夹名是常见分类则直接用，否则归到'其他'。"""
    top = folder.strip().strip("/\\")
    if not top:
        return "其他"
    # 若文件夹名本身就是分类（如"办公软件"），直接用
    known = {"办公", "办公软件", "浏览器", "开发", "开发工具", "设计", "影音", "娱乐",
             "安全", "系统工具", "网络", "通讯", "教育", "游戏", "驱动", "AI", "其他"}
    if top in known:
        return top
    # 文件夹名太长或像软件名，归到其他
    if len(top) > 8:
        return "其他"
    return top


def _info_for_file(path: str, relative_folder: str) -> dict[str, Any]:
    """提取单个包的信息。"""
    filename = os.path.basename(path)
    vi = sysutil.file_version_info(path)
    inferred = _infer_name(filename)
    # 优先用文件名推断的安装包名（更贴近用户认知）；
    # PE 里的 ProductName 常是"Microsoft® Windows® Operating System"这类通用串，仅作兜底。
    name = inferred or vi.get("name") or filename
    desc = vi.get("description") or ""
    # 若推断名与 PE 描述不同且描述更有信息量，用描述补充简介
    if desc and desc.lower() == name.lower():
        desc = ""
    info = {
        "name": name,
        "version": vi.get("version", ""),
        "publisher": vi.get("company", ""),
        "description": desc,
        "filename": filename,
        "path": path,
        "size": os.path.getsize(path) if os.path.isfile(path) else 0,
        "size_text": sysutil.human_size(os.path.getsize(path)) if os.path.isfile(path) else "",
        "kind": "msi" if path.lower().endswith(".msi") else "exe",
        "category": _classify(relative_folder, name),
        "icon": "",
    }
    return info


def scan(directory: str, force: bool = False) -> dict[str, Any]:
    """扫描离线包目录，返回 {packages, categories, count, directory, error}。"""
    result: dict[str, Any] = {
        "packages": [], "categories": [], "count": 0,
        "directory": directory, "error": "",
    }
    if not directory or not os.path.isdir(directory):
        result["error"] = "目录不存在或不可访问"
        return result

    try:
        # 检查缓存（目录 mtime 变化则重扫）
        mtime = os.path.getmtime(directory)
        cached = _CACHE.get(directory)
        if cached and not force and abs(cached[0] - mtime) < 1:
            packages = cached[1]
        else:
            packages = []
            for root, dirs, files in os.walk(directory):
                # 跳过隐藏目录与常见缓存目录
                dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in ("__pycache__", "node_modules")]
                rel = os.path.relpath(root, directory)
                folder = "" if rel == "." else rel
                for f in files:
                    if not f.lower().endswith((".exe", ".msi")):
                        continue
                    full = os.path.join(root, f)
                    try:
                        packages.append(_info_for_file(full, folder))
                    except Exception:
                        # 单个包提取失败不影响整体
                        packages.append({
                            "name": _infer_name(f), "version": "", "publisher": "",
                            "description": "", "filename": f, "path": full,
                            "size": 0, "size_text": "", "kind": "msi" if f.lower().endswith(".msi") else "exe",
                            "category": _classify(folder, f), "icon": "",
                        })
            # 批量提取所有安装包图标，一次 PowerShell 调用
            icon_map = sysutil.exe_icons_base64([p["path"] for p in packages if p.get("path")])
            for p in packages:
                p["icon"] = icon_map.get(p.get("path") or "", "")
            _CACHE[directory] = (mtime, packages)

        # 回填此前保存的联网补全信息（名称/版本/发布者/分类/简介）
        enrich_data = _load_enrich()
        for p in packages:
            saved = enrich_data.get(p.get("path") or "")
            if isinstance(saved, dict):
                for k, v in saved.items():
                    if v not in (None, ""):
                        p[k] = v

        result["packages"] = packages
        result["count"] = len(packages)
        cats: dict[str, int] = {}
        for p in packages:
            c = p.get("category") or "其他"
            cats[c] = cats.get(c, 0) + 1
        result["categories"] = [{"name": k, "count": v} for k, v in sorted(cats.items())]
    except Exception as exc:
        result["error"] = f"扫描失败: {exc}"
    return result


def clear_cache(directory: str | None = None) -> None:
    if directory:
        _CACHE.pop(directory, None)
    else:
        _CACHE.clear()
