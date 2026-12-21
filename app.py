# -*- coding: utf-8 -*-
"""
app.py - 小百软件管家 本地 Web 服务（仅标准库）
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import engine
import installed
import packagescan
import enrich
import download as downloader
import sysutil

BASE = Path(sysutil.app_base_dir())
EMBEDDED_HTML: str = ""
EMBEDDED_QR: str = ""  # base64 编码的二维码 PNG（打包时注入）
CONFIG_PATH = BASE / "config.json"
# 提权握手文件：旧进程写入目标端口/令牌，新管理员进程读后确认并标记就绪
ELEVATE_FILE = BASE / ".elevate.json"

# 默认配置：优先 D:\Program Files（多数用户软件装 D 盘），无 D 盘则回退系统盘
def _default_install_dir() -> str:
    for drive in ("D:", "E:", os.environ.get("SystemDrive", "C:")):
        if drive and os.path.isdir(drive + os.sep):
            return os.path.join(drive + os.sep, "Program Files")
    return os.path.join(os.environ.get("SystemDrive", "C:"), os.sep, "Program Files")


DEFAULT_CONFIG = {
    "packages_dir": sysutil.default_packages_dir(),
    "install_dir": _default_install_dir(),
}


def load_config() -> dict:
    """读配置；相对路径按当前程序目录重定位，离线包目录失效时回退默认。

    这样整目录拷到其它电脑后，无需手改 config.json 里写死的旧盘符路径。
    """
    cfg = dict(DEFAULT_CONFIG)
    try:
        if CONFIG_PATH.exists():
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    except Exception:
        pass
    for key in ("packages_dir", "install_dir"):
        if cfg.get(key):
            cfg[key] = sysutil.resolve_config_path(cfg[key])
    if not cfg.get("packages_dir") or not os.path.isdir(cfg["packages_dir"]):
        cfg["packages_dir"] = DEFAULT_CONFIG["packages_dir"]
    return cfg


def save_config(cfg: dict) -> None:
    """写配置；离线包目录存相对路径，默认安装目录维持绝对路径。"""
    try:
        out = dict(cfg)
        if out.get("packages_dir"):
            out["packages_dir"] = sysutil.to_relative_path(out["packages_dir"])
        CONFIG_PATH.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _find_free_port(start: int = 8860, skip: int = 0) -> int:
    """探测一个空闲 TCP 端口（本地回环），供提权新进程绑定。"""
    import socket
    for p in range(start, start + 200):
        if p == skip:
            continue
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", p))
            return p
        except OSError:
            continue
        finally:
            s.close()
    return start + 1


class Handler(BaseHTTPRequestHandler):
    server_version = "XBSoftManager/1.0"

    def log_message(self, fmt: str, *args) -> None:
        return

    def _send(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, status: int = 200) -> None:
        self._send(json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8", status)

    def _html(self) -> None:
        if EMBEDDED_HTML:
            self._send(EMBEDDED_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        try:
            self._send((BASE / "index.html").read_bytes(), "text/html; charset=utf-8")
        except OSError as exc:
            self._json({"error": f"页面读取失败: {exc}"}, 500)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length", 0))
        if not length:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path, params = parsed.path, parse_qs(parsed.query)
        if path in ("/", "/index.html"):
            self._html()
        elif path == "/api/health":
            self._json({"ok": True, "admin": sysutil.is_admin()})
        elif path == "/api/elevate_status":
            """旧页面轮询：管理员新进程是否已在目标端口就绪。"""
            token = (params.get("token") or [""])[0]
            try:
                d = json.loads(ELEVATE_FILE.read_text(encoding="utf-8"))
                ready = bool(d.get("ready")) and d.get("token") == token
                self._json({"ok": True, "ready": ready,
                            "port": d.get("port"), "admin": sysutil.is_admin()})
            except Exception:
                self._json({"ok": True, "ready": False})
        elif path == "/api/qr":
            # 二维码：优先内嵌常量，否则读同目录 qr.png
            if EMBEDDED_QR:
                import base64
                try:
                    self._send(base64.b64decode(EMBEDDED_QR), "image/png")
                except Exception:
                    self._json({"error": "二维码解码失败"}, 500)
            else:
                try:
                    self._send((BASE / "qr.png").read_bytes(), "image/png")
                except OSError:
                    self._json({"error": "二维码不存在"}, 404)
        elif path == "/api/config":
            self._json(load_config())
        elif path == "/api/packages":
            try:
                cfg = load_config()
                force = params.get("force", ["0"])[0] == "1"
                self._json(packagescan.scan(cfg["packages_dir"], force=force))
            except Exception as exc:
                self._json({"error": str(exc), "packages": [], "categories": []}, 200)
        elif path == "/api/installed":
            try:
                force = params.get("force", ["0"])[0] == "1"
                self._json(installed.enumerate_installed(force=force))
            except Exception as exc:
                self._json({"error": str(exc), "apps": []}, 200)
        elif path == "/api/find":
            """联网查找软件官方安装包候选（搜索本地没有的安装包时使用）。"""
            try:
                q = (params.get("q") or [""])[0]
                self._json(downloader.find_software(q))
            except Exception as exc:
                self._json({"ok": False, "candidates": [], "note": str(exc)}, 200)
        elif path == "/api/task":
            tid = (params.get("id") or [""])[0]
            task = engine.get_task(tid)
            if task is None:
                self._json({"error": "任务不存在"}, 404)
            else:
                self._json(task)
        else:
            self._json({"error": "Not Found"}, 404)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/config":
            try:
                data = self._body()
                cfg = load_config()
                for k in ("packages_dir", "install_dir"):
                    if k in data:
                        cfg[k] = str(data[k])
                save_config(cfg)
                # 包目录变了要重扫
                packagescan.clear_cache()
                self._json({"ok": True, "config": cfg})
            except Exception as exc:
                self._json({"error": str(exc)}, 400)
        elif path == "/api/mkdir":
            try:
                data = self._body()
                d = str(data.get("path") or "")
                ok = sysutil.ensure_dir(d)
                self._json({"ok": ok, "path": d})
            except Exception as exc:
                self._json({"error": str(exc)}, 400)
        elif path == "/api/install":
            try:
                data = self._body()
                items = data.get("packages", [])
                if not isinstance(items, list) or not items:
                    self._json({"error": "请先选择要安装的软件"}, 400)
                    return
                cfg = load_config()
                target = str(data.get("install_dir") or cfg["install_dir"])
                tid = engine.install_queue(items, target)
                self._json({"ok": True, "task_id": tid})
            except Exception as exc:
                self._json({"error": str(exc)}, 400)
        elif path == "/api/uninstall":
            try:
                data = self._body()
                apps = data.get("apps", [])
                if not isinstance(apps, list) or not apps:
                    self._json({"error": "请先选择要卸载的软件"}, 400)
                    return
                tid = engine.uninstall_queue(apps)
                self._json({"ok": True, "task_id": tid})
            except Exception as exc:
                self._json({"error": str(exc)}, 400)
        elif path == "/api/enrich":
            """联网补全安装包信息（本地规则 + 联网检索）。"""
            try:
                data = self._body()
                pkg = data.get("package", {})
                do_web = data.get("web", True)
                if not isinstance(pkg, dict) or not pkg:
                    self._json({"error": "缺少安装包信息"}, 400)
                    return
                result = enrich.enrich_package(pkg, do_web=bool(do_web))
                self._json({"ok": True, **result})
            except Exception as exc:
                self._json({"error": str(exc)}, 400)
        elif path == "/api/enrich_save":
            """保存补全结果到本地，下次扫描自动回填，避免重复联网。"""
            try:
                data = self._body()
                path_key = str(data.get("path") or "")
                fields = data.get("fields") or {}
                if not path_key or not isinstance(fields, dict):
                    self._json({"error": "缺少路径或字段"}, 400)
                    return
                packagescan.save_enrichment(path_key, fields)
                self._json({"ok": True})
            except Exception as exc:
                self._json({"error": str(exc)}, 400)
        elif path == "/api/download":
            """下载联网定位到的官方安装包到离线包目录（不自动安装）。"""
            try:
                data = self._body()
                items = data.get("candidates") or []
                if not isinstance(items, list) or not items:
                    self._json({"error": "请先选择要下载的安装包来源"}, 400)
                    return
                cfg = load_config()
                dest = str(data.get("dest_dir") or cfg["packages_dir"])
                tid = downloader.download_queue(items, dest)
                self._json({"ok": True, "task_id": tid})
            except Exception as exc:
                self._json({"error": str(exc)}, 400)
        elif path == "/api/preview_install":
            """预览安装参数（不执行），用于前端展示静默/清爽/目录策略。"""
            try:
                data = self._body()
                item = data.get("package", {})
                cfg = load_config()
                target = str(data.get("install_dir") or cfg["install_dir"])
                src = str(item.get("path") or "")
                kind = engine.detect_kind(src) if src else "generic"
                info = engine.build_install_args(src, kind, target)
                self._json({"ok": True, **info})
            except Exception as exc:
                self._json({"error": str(exc)}, 400)
        elif path == "/api/elevate":
            """以管理员权限无缝重启：探测空闲端口 → 写握手文件 → UAC 提权。

            返回新端口与令牌；前端据此轮询 /api/elevate_status，就绪后原地跳转。
            旧进程不在此处退出，而是由前端跳转成功后调用 /api/elevate_done 关闭。
            """
            try:
                cur_port = self.server.server_address[1]
                # 探测一个空闲端口给管理员新进程（从 8860 起，跳过当前端口）
                new_port = _find_free_port(start=8860, skip=cur_port)
                token = uuid.uuid4().hex
                ELEVATE_FILE.write_text(json.dumps({
                    "token": token, "port": new_port, "ready": False,
                }), encoding="utf-8")
                ok, msg = sysutil.elevate(token)
                if not ok:
                    try:
                        ELEVATE_FILE.unlink(missing_ok=True)
                    except Exception:
                        pass
                    self._json({"ok": False, "message": msg})
                    return
                self._json({"ok": True, "message": msg, "port": new_port, "token": token})
            except Exception as exc:
                self._json({"ok": False, "message": str(exc)}, 400)
        elif path == "/api/elevate_done":
            """前端跳转成功后调用：确认即将离开，旧进程延时自行退出。"""
            try:
                self._json({"ok": True})
                threading.Timer(0.8, lambda: os._exit(0)).start()
            except Exception as exc:
                self._json({"ok": False, "message": str(exc)}, 400)
        else:
            self._json({"error": "Not Found"}, 404)


def main() -> None:
    # 提权新进程：--elevated --token <token>。绑定握手文件指定的端口，
    # 就绪后标记 ready，且不另开浏览器（由旧页面原地跳转过来）。
    elevated = "--elevated" in sys.argv
    token = ""
    if "--token" in sys.argv:
        try:
            token = sys.argv[sys.argv.index("--token") + 1]
        except (IndexError, ValueError):
            token = ""
    want_port = 0
    if elevated:
        try:
            d = json.loads(ELEVATE_FILE.read_text(encoding="utf-8"))
            if d.get("token") == token:
                want_port = int(d.get("port") or 0)
        except Exception:
            pass

    server = None
    port = None
    if want_port:
        try:
            server = ThreadingHTTPServer(("127.0.0.1", want_port), Handler)
            port = want_port
        except OSError:
            server = None  # 端口被抢，回退动态探测
    if server is None:
        for candidate in range(8860, 8900):
            try:
                server = ThreadingHTTPServer(("127.0.0.1", candidate), Handler)
                port = candidate
                break
            except OSError:
                continue
    if server is None:
        msg = "无法绑定本地端口（8860-8899 均被占用）。"
        print(msg)
        try:
            (BASE / "启动失败.txt").write_text(msg, encoding="utf-8")
        except Exception:
            pass
        return

    url = f"http://127.0.0.1:{port}"
    print("=" * 56)
    print("  小百软件管家 v1.0 · 清爽装卸")
    print(f"  已启动: {url}")
    if elevated:
        print("  管理员权限已就绪")
        # 管理员进程绑定成功、服务即将提供，标记握手就绪供旧页面跳转
        try:
            d = json.loads(ELEVATE_FILE.read_text(encoding="utf-8"))
            if d.get("token") == token:
                d["ready"] = True
                d["port"] = port
                ELEVATE_FILE.write_text(json.dumps(d), encoding="utf-8")
        except Exception:
            pass
    else:
        print("  提示：卸载/安装系统级软件需以管理员身份运行")
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    print("  按 Ctrl+C 退出")
    print("=" * 56)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
