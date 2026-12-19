# -*- coding: utf-8 -*-
"""
build.py - 把小百软件管家打包成单个自包含 Python 文件
生成「小百软件管家.py」：内嵌界面与二维码，拷到任意装 Python 3 的电脑即可运行。
用法: python build.py
"""
from __future__ import annotations

import base64
from pathlib import Path

BASE = Path(__file__).resolve().parent
MODULES = ["sysutil.py", "packagescan.py", "installed.py", "engine.py", "enrich.py", "download.py", "app.py"]

TOP_IMPORTS = """import sys as _sys
import types as _types
import __future__
import json, os, platform, re, subprocess, threading, webbrowser, time
import html, socket, urllib.parse, urllib.request, base64, struct, ctypes, uuid
from datetime import datetime
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from typing import Any, Callable
"""


def _strip_main(src: str) -> str:
    import re
    return re.split(r"\n\s*if __name__ == ['\"]__main__['\"]\s*:", src)[0].rstrip()


def main() -> None:
    html = (BASE / "index.html").read_text(encoding="utf-8")
    qr_b64 = base64.b64encode((BASE / "qr.png").read_bytes()).decode("ascii")

    parts: list[str] = []
    parts.append("#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n")
    parts.append('"""\n小百软件管家 - 单文件版\n软件装卸一站搞定 · 清爽无捆绑\n'
                 '生成自 build.py，请勿手动编辑。运行: python 小百软件管家.py\n"""\n')
    parts.append(TOP_IMPORTS + "\n")

    for module in MODULES:
        src = _strip_main((BASE / module).read_text(encoding="utf-8"))
        stem = module[:-3]
        parts.append(f"_{stem}_src = {src!r}\n\n")

    parts.append('''
def _install(_name: str, _src: str):
    _m = _types.ModuleType(_name)
    _m.__file__ = _name + ".py"
    _sys.modules[_name] = _m
    exec(compile(_src, _name + ".py", "exec"), _m.__dict__)
    return _m

''')
    for module in MODULES:
        stem = module[:-3]
        parts.append(f"_{stem} = _install('{stem}', _{stem}_src)\n")
    parts.append("\n")

    parts.append("# " + "=" * 20 + " 内嵌资源 " + "=" * 20 + "\n")
    parts.append("_app.EMBEDDED_HTML = " + repr(html) + "\n")
    parts.append("_app.EMBEDDED_QR = " + repr(qr_b64) + "\n\n")
    parts.append("if __name__ == '__main__':\n    _app.main()\n")

    combined = "".join(parts)
    out = BASE / "小百软件管家.py"
    out.write_text(combined, encoding="utf-8")
    print(f"已生成: {out} ({out.stat().st_size / 1024:.1f} KB)")

    # 自检：编译 + 导入 + 关键函数可执行
    import importlib.util
    spec = importlib.util.spec_from_file_location("_sm_check", out)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert hasattr(mod, "_app") and hasattr(mod._app, "main"), "app 模块未安装"
    assert hasattr(mod, "_packagescan") and hasattr(mod._packagescan, "scan"), "packagescan 未安装"
    assert hasattr(mod, "_installed") and hasattr(mod._installed, "enumerate_installed"), "installed 未安装"
    assert mod._app.EMBEDDED_HTML and mod._app.EMBEDDED_QR, "内嵌资源未注入"
    assert hasattr(mod, "_enrich") and hasattr(mod._enrich, "enrich_package"), "enrich 未安装"
    assert hasattr(mod, "_download") and hasattr(mod._download, "find_software"), "download 未安装"
    assert hasattr(mod, "_engine") and hasattr(mod._engine, "new_task"), "任务接口未安装"
    info = mod._engine.build_install_args("test.exe", "nsis", "D:\\小百软件")
    assert info["kind"] == "nsis" and "/D=" in " ".join(info["argv"]), "安装参数生成异常"
    print(f"自检通过: 安装参数={info['argv']}")


if __name__ == "__main__":
    main()
