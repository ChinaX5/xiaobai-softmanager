# -*- coding: utf-8 -*-
"""
sysutil.py - 系统公共工具（零第三方依赖）
PowerShell 调用 / JSON 兼容层 / 图标提取 / 提权判断 / 路径工具
"""
from __future__ import annotations

import base64
import os
import struct
import subprocess
import sys
import zlib
from typing import Any


def run(argv: list[str], timeout: int = 60) -> str:
    """执行命令返回 stdout（utf-8，失败返回空）。"""
    try:
        p = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout,
            encoding="utf-8", errors="replace",
        )
        return p.stdout.strip()
    except Exception:
        return ""


def ps(script: str, timeout: int = 60) -> str:
    """执行 PowerShell 脚本，返回 stdout。兼容 Win7 的 PowerShell 2.0。"""
    argv = [
        "powershell.exe", "-NoProfile", "-NonInteractive",
        "-ExecutionPolicy", "Bypass", "-Command", script,
    ]
    return run(argv, timeout=timeout)


def ps_json(script: str, timeout: int = 60) -> Any:
    """执行 PowerShell 脚本并解析其输出的 JSON。"""
    out = ps(script, timeout=timeout)
    if not out:
        return None
    # 兼容输出里夹带警告行：从第一个 { 或 [ 开始截取
    import json
    for marker in ("{", "["):
        idx = out.find(marker)
        if idx >= 0:
            try:
                return json.loads(out[idx:])
            except Exception:
                pass
    return None


# PowerShell 脚本通用头：UTF-8 输出 + Win7/PS2.0 的 JSON 兼容函数
PS_HEADER = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'SilentlyContinue'
function ConvertTo-JsonCompat {
    param($Data)
    if (Get-Command ConvertTo-Json -ErrorAction SilentlyContinue) {
        $Data | ConvertTo-Json -Depth 8 -Compress
    } else {
        Add-Type -AssemblyName System.Web.Extensions -ErrorAction SilentlyContinue
        $js = New-Object System.Web.Script.Serialization.JavaScriptSerializer
        $js.MaxJsonLength = 20971520
        $js.Serialize($Data)
    }
}
function Get-CimSafe {
    param([string]$Class)
    if (Get-Command Get-CimInstance -ErrorAction SilentlyContinue) {
        Get-CimInstance -Class $Class -ErrorAction Stop
    } else {
        Get-WmiObject -Class $Class -ErrorAction Stop
    }
}
"""


def is_admin() -> bool:
    """判断是否以管理员权限运行。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def elevate(token: str = "") -> tuple[bool, str]:
    """通过 UAC 以管理员权限重新启动本程序（无缝接管当前标签页）。

    调用 ShellExecuteW(runas) 拉起授权窗口；用户点“是”后新进程以管理员运行，
    带 --elevated 标志与新端口/令牌参数。新进程绑定指定端口、写就绪握手文件、
    且不再另开浏览器；旧页面轮询确认管理员进程就绪后原地跳转到新端口。
    返回 (是否成功发起, 说明)。
    """
    if sys.platform != "win32":
        return False, "仅 Windows 支持提权"
    if is_admin():
        return False, "已经是管理员权限"
    try:
        import ctypes
        extra = " --elevated" + (f" --token {token}" if token else "")
        if getattr(sys, "frozen", False):  # PyInstaller exe
            target = sys.executable
            args = extra.strip()
        else:  # python 脚本运行（含单文件版）
            target = sys.executable
            script = os.path.abspath(sys.argv[0]) if sys.argv else ""
            args = '"' + script + '"' + extra
        ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", target, args, None, 1)
        if ret > 32:
            return True, "已弹出授权窗口"
        if ret == 5:
            return False, "授权被拒绝"
        return False, "提权失败，请右键以管理员身份运行"
    except Exception as exc:
        return False, str(exc)


def _ps_quote(s: str) -> str:
    """把字符串转成 PowerShell 单引号字面量（内部单引号加倍）。"""
    return "'" + str(s).replace("'", "''") + "'"


# PowerShell 图标提取脚本：System.Drawing.ExtractAssociatedIcon -> PNG -> base64
# 用分隔符批量处理多个路径，一次 PowerShell 调用提取所有图标，避免逐个调用开销。
_ICON_PS = r'''
Add-Type -AssemblyName System.Drawing
$sep = "@@@SMSEP@@@"
$paths = $INPUT_PATHS -split [regex]::Escape($sep)
$out = New-Object System.Collections.ArrayList
foreach ($p in $paths) {
  $b64 = ""
  if ($p -and (Test-Path -LiteralPath $p)) {
    try {
      $ico = [System.Drawing.Icon]::ExtractAssociatedIcon($p)
      if ($null -ne $ico) {
        $bmp = $ico.ToBitmap()
        $ms = New-Object System.IO.MemoryStream
        $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
        $b64 = [Convert]::ToBase64String($ms.ToArray())
        $ms.Dispose(); $bmp.Dispose(); $ico.Dispose()
      }
    } catch { $b64 = "" }
  }
  [void]$out.Add($b64)
}
[Console]::Out.Write(($out -join $sep))
'''


def _u16(b: bytes, o: int) -> int:
    return struct.unpack_from("<H", b, o)[0]


def _u32(b: bytes, o: int) -> int:
    return struct.unpack_from("<I", b, o)[0]


def _i32(b: bytes, o: int) -> int:
    return struct.unpack_from("<i", b, o)[0]


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    """构造一个 PNG chunk（长度 + 类型 + 数据 + CRC32）。"""
    return (struct.pack(">I", len(data)) + tag + data +
            struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def _dib_to_png(blob: bytes) -> bytes:
    """把 ICO 里的 DIB/BMP 位图（BITMAPINFOHEADER + XOR + AND mask）转成 PNG。

    纯标准库实现：32bpp 取 BGRA，24bpp 取 BGR，8/4bpp 走调色板；
    AND mask 作为透明通道。失败返回空字节。
    """
    try:
        if len(blob) < 40:
            return b""
        header_size = _u32(blob, 0)
        if header_size < 40 or header_size > len(blob):
            return b""
        width = _i32(blob, 4)
        height2 = _i32(blob, 8)          # ICO 中高度是实际高度的 2 倍（含 AND mask）
        height = abs(height2) // 2
        bpp = _u16(blob, 14)
        compression = _u32(blob, 16)
        if width <= 0 or height <= 0 or width > 512 or height > 512:
            return b""
        if compression not in (0, 3):    # BI_RGB 或 BI_BITFIELDS
            return b""
        # BI_BITFIELDS 时掩码紧跟头部（3 或 4 个 DWORD）
        pixel_off = header_size
        if compression == 3:
            pixel_off += 12
        row_bits = width * bpp
        row_bytes = ((row_bits + 31) // 32) * 4
        if pixel_off + row_bytes * height > len(blob):
            return b""

        palette: list[tuple[int, int, int]] = []
        if bpp <= 8:
            colors = _u32(blob, 32) or (1 << bpp)
            if pixel_off + colors * 4 > len(blob):
                return b""
            for i in range(colors):
                o = header_size + i * 4
                palette.append((blob[o + 2], blob[o + 1], blob[o]))  # BGR -> RGB

        and_off = pixel_off + row_bytes * height
        and_row = ((width + 31) // 32) * 4

        raw = bytearray()
        top_down = height2 < 0
        for y in range(height):
            src_y = y if top_down else (height - 1 - y)
            row_start = pixel_off + src_y * row_bytes
            and_start = and_off + src_y * and_row
            raw.append(0)  # PNG filter: None
            for x in range(width):
                r = g = b = 0
                a = 255
                if bpp == 32:
                    o = row_start + x * 4
                    b, g, r, a = blob[o], blob[o + 1], blob[o + 2], blob[o + 3]
                elif bpp == 24:
                    o = row_start + x * 3
                    b, g, r = blob[o], blob[o + 1], blob[o + 2]
                elif bpp in (8, 4):
                    if bpp == 8:
                        idx = blob[row_start + x]
                    else:
                        idx = (blob[row_start + x // 2] >> (4 if x % 2 == 0 else 0)) & 0xF
                    if idx < len(palette):
                        r, g, b = palette[idx]
                else:
                    return b""
                # AND mask：1 表示该像素透明
                if and_start + x // 8 < len(blob):
                    if blob[and_start + x // 8] & (0x80 >> (x % 8)):
                        a = 0
                raw.extend((r, g, b, a))

        ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
        return (b"\x89PNG\r\n\x1a\n" +
                _png_chunk(b"IHDR", ihdr) +
                _png_chunk(b"IDAT", zlib.compress(bytes(raw), 9)) +
                _png_chunk(b"IEND", b""))
    except Exception:
        return b""


def pe_icon_data(path: str) -> bytes:
    """从 PE 文件资源里提取最大的 PNG 图标（现代 exe 的 256x256 图标为 PNG）。

    纯标准库解析，不依赖 PowerShell；找不到 PNG 图标时返回空 bytes。
    调用方负责回退到 ExtractAssociatedIcon。
    """
    try:
        with open(path, "rb") as f:
            data = f.read()
        if data[:2] != b"MZ" or len(data) < 0x40:
            return b""
        pe_off = _u32(data, 0x3C)
        if data[pe_off:pe_off + 4] != b"PE\0\0":
            return b""
        coff = pe_off + 4
        n_sections = _u16(data, coff + 2)
        opt_size = _u16(data, coff + 16)
        opt = coff + 20
        magic = _u16(data, opt)
        if magic == 0x10B:      # PE32
            dd = opt + 96
        elif magic == 0x20B:    # PE32+
            dd = opt + 112
        else:
            return b""
        res_rva = _u32(data, dd + 16)   # DataDirectory[2] = Resource
        if not res_rva:
            return b""
        sections: list[tuple[int, int, int, int]] = []
        sec = opt + opt_size
        for i in range(n_sections):
            o = sec + i * 40
            if o + 40 > len(data):
                break
            sections.append((_u32(data, o + 12), _u32(data, o + 8),
                             _u32(data, o + 20), _u32(data, o + 16)))

        def rva2off(rva: int):
            for vaddr, vsize, raddr, rsize in sections:
                if vaddr <= rva < vaddr + max(vsize, rsize):
                    return raddr + (rva - vaddr)
            return None

        base = rva2off(res_rva)
        if base is None:
            return b""

        def entries(off: int) -> list[tuple[int, int]]:
            if off + 16 > len(data):
                return []
            n = _u16(data, off + 12) + _u16(data, off + 14)
            out: list[tuple[int, int]] = []
            for i in range(n):
                eo = off + 16 + i * 8
                if eo + 8 > len(data):
                    break
                out.append((_u32(data, eo), _u32(data, eo + 4)))
            return out

        def leaf_data(off: int) -> bytes:
            """资源目录第三层通常是 LANGUAGE，其下为数据项。"""
            for _nm, _of in entries(off):
                d = base + (_of & 0x7FFFFFFF)
                if d + 8 > len(data):
                    continue
                rva, size = _u32(data, d), _u32(data, d + 4)
                o = rva2off(rva)
                if o is not None and 0 < size <= 8 * 1024 * 1024:
                    return data[o:o + size]
            return b""

        group_blob = b""
        icon_dir_off = None
        for nm, of in entries(base):
            if nm == 14 and not group_blob:    # RT_GROUP_ICON
                gd = base + (of & 0x7FFFFFFF)
                for nm2, of2 in entries(gd):
                    group_blob = leaf_data(base + (of2 & 0x7FFFFFFF))
                    if group_blob:
                        break
            elif nm == 3:                       # RT_ICON
                icon_dir_off = base + (of & 0x7FFFFFFF)
        if not group_blob or icon_dir_off is None:
            return b""
        if len(group_blob) < 6:
            return b""
        count = _u16(group_blob, 4)
        best = b""
        best_px = 0
        for i in range(count):
            eo = 6 + i * 14
            if eo + 14 > len(group_blob):
                break
            w = group_blob[eo] or 256
            h = group_blob[eo + 1] or 256
            icon_id = _u16(group_blob, eo + 12)
            for nm2, of2 in entries(icon_dir_off):
                if nm2 != icon_id:
                    continue
                blob = leaf_data(base + (of2 & 0x7FFFFFFF))
                if w * h <= best_px:
                    continue
                png = b""
                if blob[:8] == b"\x89PNG\r\n\x1a\n":
                    png = blob                      # 已是 PNG，直接用
                elif len(blob) >= 40 and _u32(blob, 0) >= 40:
                    png = _dib_to_png(blob)         # DIB/BMP -> PNG（高清关键）
                if png:
                    best_px, best = w * h, png
        return best
    except Exception:
        return b""


def exe_icons_base64(paths: list[str]) -> dict[str, str]:
    """批量从 exe/dll 提取高清图标。返回 {原路径: data-url} （失败项不在结果里）。

    优先用纯 Python 解析 PE 资源取最大 PNG 图标（清晰），失败再用 PowerShell
    ExtractAssociatedIcon 兜底；PowerShell 仅调用一次处理全部回退项。
    """
    result: dict[str, str] = {}
    if sys.platform != "win32" or not paths:
        return result
    # 去重 + 过滤不存在的文件
    uniq: list[str] = []
    seen: set[str] = set()
    for p in paths:
        if not p or p in seen:
            continue
        seen.add(p)
        if os.path.isfile(p):
            uniq.append(p)
    if not uniq:
        return result
    # 第一步：PE 资源高清图标（纯 Python，快）
    fallback: list[str] = []
    for p in uniq:
        blob = pe_icon_data(p)
        if blob:
            result[p] = "data:image/png;base64," + base64.b64encode(blob).decode("ascii")
        elif p.lower().endswith((".exe", ".dll")):
            fallback.append(p)
    if not fallback:
        return result
    # 第二步：PowerShell 兜底
    # 只处理 PE 未命中的回退项；绝不覆盖已提取到的高清图标
    paths = fallback
    sep = "@@@SMSEP@@@"
    joined = ("@(" + ",".join(_ps_quote(p) for p in paths) + ") -join " + _ps_quote(sep))
    script = "$INPUT_PATHS = " + joined + "\n" + _ICON_PS
    try:
        out = ps(script, timeout=120)
    except Exception:
        return result
    if not out:
        return result
    parts = out.split(sep)
    for i, p in enumerate(paths):
        if i < len(parts) and parts[i].strip():
            result[p] = "data:image/png;base64," + parts[i].strip()
    return result


def exe_icon_base64(path: str) -> str:
    """从 exe/dll 提取首个图标，返回 data:image/png;base64 字符串。失败返回空串。"""
    if not path:
        return ""
    return exe_icons_base64([path]).get(path, "")


def file_version_info(path: str) -> dict[str, str]:
    """读取 exe 的版本资源：名称/版本/公司/描述。"""
    result = {"name": "", "version": "", "company": "", "description": ""}
    if sys.platform != "win32" or not path or not os.path.isfile(path):
        return result
    script = PS_HEADER + r"""
$p = %s
$ver = (Get-Item $p).VersionInfo
ConvertTo-JsonCompat -Data @{
  name        = [string]$ver.ProductName
  version     = [string]$ver.ProductVersion
  company     = [string]$ver.CompanyName
  description = [string]$ver.FileDescription
}
""" % repr(path)
    data = ps_json(script, timeout=20)
    if isinstance(data, dict):
        for k in result:
            result[k] = str(data.get(k, "") or "")
    return result


def human_size(n: int) -> str:
    """字节数转可读大小。"""
    try:
        n = int(n)
    except Exception:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def app_base_dir() -> str:
    """程序所在目录（打包后=exe 所在目录，源码版=脚本所在目录）。

    打包后必须用 sys.executable：exe 从快捷方式/其它工作目录启动时，
    sys.argv[0] 与 __file__ 都不可靠，只有 sys.executable 恒指向 exe 本体。
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(sys.argv[0]))


def default_packages_dir() -> str:
    """默认离线包目录：程序目录下的 安装包。"""
    return os.path.join(app_base_dir(), "安装包")


def resolve_config_path(path: str, base: str = None) -> str:
    """把配置中的路径解析为绝对路径；相对路径基于当前程序目录。

    这样换电脑后，即使整目录被拷到另一个盘符/路径，相对记录也能自动跟随。
    """
    if not path:
        return path
    base = base or app_base_dir()
    if os.path.isabs(path):
        return os.path.normpath(path)
    return os.path.normpath(os.path.join(base, path))


def to_relative_path(path: str, base: str = None) -> str:
    """把位于程序目录内的绝对路径转相对路径，便于整目录迁移。

    程序目录之外的路径（如默认安装目录 D:\\Program Files）保持绝对路径。
    """
    if not path:
        return path
    base = base or app_base_dir()
    try:
        abs_path = os.path.abspath(path)
        abs_base = os.path.abspath(base)
        if os.path.commonpath([abs_base, abs_path]) == abs_base:
            return os.path.relpath(abs_path, abs_base)
    except Exception:
        pass
    return path


def ensure_dir(path: str) -> bool:
    try:
        os.makedirs(path, exist_ok=True)
        return True
    except Exception:
        return False
