# -*- coding: utf-8 -*-
"""
engine.py - 安装/卸载执行引擎
安装：识别 NSIS / Inno Setup / MSI / InstallShield，套静默参数 + 指定目录 + 清爽参数。
卸载：调用官方卸载器静默执行（UWP 走 Remove-AppxPackage）。支持队列依次执行。
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from typing import Any, Callable

import sysutil

# 任务状态（供前端轮询）
_TASKS: dict[str, dict[str, Any]] = {}
_TASK_LOCK = threading.Lock()


# ------------------------------------------------------------
# 安装包类型识别
# ------------------------------------------------------------
def detect_kind(path: str) -> str:
    """通过文件头特征识别安装包类型。"""
    if path.lower().endswith(".msi"):
        return "msi"
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
        data = head.lower()
        if b"nullsoft" in data or b"nsis" in data:
            return "nsis"
        if b"inno setup" in data or b"inno" in data:
            return "inno"
        if b"installshield" in data or b"installshield" in data:
            return "installshield"
        # MSI 也可能是 exe 引导（较少）
        if b"windows installer" in data:
            return "msi"
    except Exception:
        pass
    return "generic"


# ------------------------------------------------------------
# 静默安装参数生成
# ------------------------------------------------------------
def build_install_args(path: str, kind: str, target_dir: str) -> dict[str, Any]:
    """生成静默安装命令。返回 {argv, note, clean_note, dir_supported}。

    clean_note 说明屏蔽广告/插件的处理。
    """
    argv: list[str] = []
    note = ""
    clean_note = "静默安装自动跳过向导中的捆绑/推荐选项"
    dir_supported = False

    if kind == "msi":
        argv = ["msiexec.exe", "/i", path, "/qn", "/norestart"]
        if target_dir:
            argv += [f'INSTALLDIR="{target_dir}"', f'APPLICATIONFOLDER="{target_dir}"']
            dir_supported = True  # 部分 MSI 支持，无法保证
            note = "MSI 包：已传 INSTALLDIR（部分包会忽略）"
        else:
            note = "MSI 包：静默安装"

    elif kind == "nsis":
        argv = [path, "/S"]
        if target_dir:
            # NSIS 的 /D= 必须放最后且不加引号
            argv += [f"/D={target_dir}"]
            dir_supported = True
            note = "NSIS 包：/S 静默 + /D= 指定目录"
        else:
            note = "NSIS 包：/S 静默"
        clean_note = "/S 静默模式跳过所有勾选页（含捆绑插件）"

    elif kind == "inno":
        argv = [path, "/VERYSILENT", "/NORESTART", "/NOICONS"]
        if target_dir:
            argv += [f'/DIR="{target_dir}"']
            dir_supported = True
            note = "Inno 包：/VERYSILENT + /DIR= 指定目录"
        else:
            note = "Inno 包：/VERYSILENT 静默"
        clean_note = "/VERYSILENT 跳过向导；/NOICONS 不建快捷方式；捆绑任务需 /MERGETASKS= 逐个关"

    elif kind == "installshield":
        argv = [path, "/s", "/v/qn"]
        if target_dir:
            argv += [f'INSTALLDIR="{target_dir}"']
            dir_supported = True
            note = "InstallShield 包：/s + INSTALLDIR（部分包忽略）"
        else:
            note = "InstallShield 包：/s 静默"

    else:  # generic
        # 未知类型：尝试常见静默参数组合，成功率不保证
        argv = [path, "/S", "/silent", "/qn"]
        note = "未知安装包类型：尝试通用静默参数，可能无效"
        clean_note = "未知类型，无法保证屏蔽捆绑项"

    return {
        "argv": argv,
        "note": note,
        "clean_note": clean_note,
        "dir_supported": dir_supported,
        "kind": kind,
    }


# ------------------------------------------------------------
# 卸载命令
# ------------------------------------------------------------
def build_uninstall(app: dict[str, Any]) -> dict[str, Any]:
    """生成卸载命令。返回 {kind, argv, script, note}。"""
    source = app.get("source", "registry")
    uninstall = str(app.get("uninstall") or "")

    if source == "appx" or uninstall.startswith("REMOVE-APPX:"):
        full = uninstall.replace("REMOVE-APPX:", "", 1) or str(app.get("key") or "")
        script = (
            sysutil.PS_HEADER + "\n" +
            "Remove-AppxPackage -Package " + repr(full) + " -ErrorAction Stop; "
            "'OK'"
        )
        return {"kind": "appx", "script": script, "note": "UWP 应用：Remove-AppxPackage"}

    # 优先用 QuietUninstallString
    quiet = str(app.get("quiet") or "")
    if quiet:
        return {"kind": "quiet", "command": quiet, "note": "使用官方静默卸载命令"}

    if uninstall:
        # 标准卸载命令，追加静默参数（尽力而为）
        cmd = uninstall
        lower = cmd.lower()
        if "msiexec" in lower and "/q" not in lower:
            cmd += " /qn /norestart"
        elif "/s" not in lower and "--silent" not in lower:
            cmd += " /S"
        return {"kind": "command", "command": cmd, "note": "官方卸载器 + 静默参数（尽力而为）"}

    return {"kind": "none", "note": "该软件未提供卸载命令（可能无卸载器）"}


# ------------------------------------------------------------
# 任务队列
# ------------------------------------------------------------
def _new_task(total: int) -> str:
    tid = str(int(time.time() * 1000))
    with _TASK_LOCK:
        _TASKS[tid] = {
            "id": tid, "total": total, "done": 0, "status": "running",
            "results": [], "started": time.time(),
        }
    return tid


def _update_task(tid: str, result: dict[str, Any]) -> None:
    with _TASK_LOCK:
        t = _TASKS.get(tid)
        if not t:
            return
        t["results"].append(result)
        t["done"] = len(t["results"])
        if t["done"] >= t["total"]:
            t["status"] = "finished"
            t["finished"] = time.time()


def get_task(tid: str) -> dict[str, Any] | None:
    with _TASK_LOCK:
        t = _TASKS.get(tid)
        return dict(t) if t else None


def new_task(total: int) -> str:
    """创建通用任务（供下载等模块复用前端轮询机制）。"""
    return _new_task(total)


def update_task(tid: str, result: dict[str, Any]) -> None:
    """更新通用任务的进度。"""
    _update_task(tid, result)


def _run_install_one(item: dict[str, Any], target_dir: str) -> dict[str, Any]:
    path = str(item.get("path") or "")
    name = str(item.get("name") or os.path.basename(path))
    if not path or not os.path.isfile(path):
        return {"name": name, "ok": False, "error": "安装包不存在"}
    kind = detect_kind(path)
    info = build_install_args(path, kind, target_dir)
    argv = info["argv"]
    try:
        p = subprocess.run(
            argv, capture_output=True, text=True, timeout=600,
            encoding="utf-8", errors="replace",
        )
        ok = p.returncode == 0
        return {
            "name": name, "ok": ok, "kind": kind,
            "note": info["note"], "clean_note": info["clean_note"],
            "returncode": p.returncode,
            "error": "" if ok else (p.stderr[-300:] or f"退出码 {p.returncode}"),
        }
    except subprocess.TimeoutExpired:
        return {"name": name, "ok": False, "kind": kind, "error": "安装超时（>10分钟）"}
    except Exception as exc:
        return {"name": name, "ok": False, "kind": kind, "error": str(exc)}


def _run_uninstall_one(app: dict[str, Any]) -> dict[str, Any]:
    name = str(app.get("name") or "未知软件")
    # 失效项：卸载器已不存在（软件可能已卸载，仅残留注册表项），拦截并友好提示
    if app.get("stale") and app.get("source") != "appx":
        return {"name": name, "ok": False,
                "error": "卸载程序已不存在，该软件可能已被卸载（残留项）。请刷新列表后重试。"}
    info = build_uninstall(app)
    if info["kind"] == "none":
        return {"name": name, "ok": False, "error": info["note"]}
    try:
        if info["kind"] == "appx":
            out = sysutil.ps(info["script"], timeout=180)
            ok = "OK" in out or not out.strip()
            return {"name": name, "ok": ok, "note": info["note"], "error": "" if ok else out[-300:]}
        cmd = info["command"]
        p = subprocess.run(
            cmd, shell=True, capture_output=True, text=True, timeout=300,
            encoding="utf-8", errors="replace",
        )
        ok = p.returncode == 0
        return {
            "name": name, "ok": ok, "note": info["note"],
            "returncode": p.returncode,
            "error": "" if ok else (p.stderr[-300:] or f"退出码 {p.returncode}"),
        }
    except subprocess.TimeoutExpired:
        return {"name": name, "ok": False, "error": "卸载超时（>5分钟）"}
    except Exception as exc:
        return {"name": name, "ok": False, "error": str(exc)}


def install_queue(items: list[dict[str, Any]], target_dir: str) -> str:
    """启动安装队列，返回任务 ID。"""
    tid = _new_task(len(items))

    def worker() -> None:
        for item in items:
            _update_task(tid, _run_install_one(item, target_dir))

    threading.Thread(target=worker, daemon=True).start()
    return tid


def uninstall_queue(apps: list[dict[str, Any]]) -> str:
    """启动卸载队列，返回任务 ID。"""
    tid = _new_task(len(apps))

    def worker() -> None:
        for app in apps:
            _update_task(tid, _run_uninstall_one(app))

    threading.Thread(target=worker, daemon=True).start()
    return tid
