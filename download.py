# -*- coding: utf-8 -*-
"""
download.py - 联网定位官方安装包并下载到离线包目录（仅标准库）

用于「搜索中未搜索到的安装包」：按软件名联网检索，优先给出官网/官方下载页，
尽力解析出可直接下载的安装包链接；用户确认后下载到离线包目录并列入安装列表。

设计原则：
- 只推荐来源明确的候选（官网域名优先），来源不明时如实标注，不伪装成"官方"。
- 下载前不执行任何安装包，只保存到离线包目录；是否安装由用户后续决定。
- 网络失败不影响其它功能；所有候选都给出来源链接供用户自行核实。
"""
from __future__ import annotations

import base64
import html
import os
import re
import socket
import threading
import urllib.parse
import urllib.request
from typing import Any, Callable

import engine
import sysutil

TIMEOUT = 12
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")
MAX_BYTES = 2 * 1024 * 1024 * 1024  # 单文件上限 2GB

# 常见软件的官方主页/下载页与域名；按关键词匹配，命中后置顶推荐
OFFICIAL: list[dict[str, str]] = [
    {"kw": "剪映|capcut|jianying", "name": "剪映专业版", "publisher": "字节跳动",
     "site": "https://www.capcut.cn/", "page": "https://www.capcut.cn/download", "domains": "capcut.cn,jianying.com"},
    {"kw": "抖音|douyin", "name": "抖音", "publisher": "字节跳动",
     "site": "https://www.douyin.com/", "page": "https://www.douyin.com/download", "domains": "douyin.com"},
    {"kw": "微信|wechat|weixin", "name": "微信", "publisher": "腾讯",
     "site": "https://weixin.qq.com/", "page": "https://weixin.qq.com/", "domains": "weixin.qq.com,qq.com"},
    {"kw": "^qq$|腾讯qq", "name": "QQ", "publisher": "腾讯",
     "site": "https://im.qq.com/", "page": "https://im.qq.com/", "domains": "im.qq.com,qq.com"},
    {"kw": "chrome|谷歌浏览器", "name": "Google Chrome", "publisher": "Google",
     "site": "https://www.google.cn/chrome/", "page": "https://www.google.cn/chrome/", "domains": "google.cn,google.com"},
    {"kw": "edge|微软浏览器", "name": "Microsoft Edge", "publisher": "微软",
     "site": "https://www.microsoft.com/edge", "page": "https://www.microsoft.com/edge/download", "domains": "microsoft.com"},
    {"kw": "firefox|火狐", "name": "Firefox", "publisher": "Mozilla",
     "site": "https://www.firefox.com.cn/", "page": "https://www.firefox.com.cn/", "domains": "firefox.com.cn,mozilla.org"},
    {"kw": "7zip|7-zip", "name": "7-Zip", "publisher": "Igor Pavlov",
     "site": "https://www.7-zip.org/", "page": "https://www.7-zip.org/download.html", "domains": "7-zip.org"},
    {"kw": "winrar", "name": "WinRAR", "publisher": "RARlab",
     "site": "https://www.win-rar.com/", "page": "https://www.win-rar.com/download.html", "domains": "win-rar.com"},
    {"kw": "bandizip|bandzip", "name": "Bandizip", "publisher": "Bandisoft",
     "site": "https://www.bandisoft.com/bandizip/", "page": "https://www.bandisoft.com/bandizip/", "domains": "bandisoft.com"},
    {"kw": "vscode|visual studio code", "name": "Visual Studio Code", "publisher": "微软",
     "site": "https://code.visualstudio.com/", "page": "https://code.visualstudio.com/Download", "domains": "visualstudio.com,microsoft.com"},
    {"kw": "pycharm", "name": "PyCharm", "publisher": "JetBrains",
     "site": "https://www.jetbrains.com/pycharm/", "page": "https://www.jetbrains.com/pycharm/download/", "domains": "jetbrains.com"},
    {"kw": "idea|intellij", "name": "IntelliJ IDEA", "publisher": "JetBrains",
     "site": "https://www.jetbrains.com/idea/", "page": "https://www.jetbrains.com/idea/download/", "domains": "jetbrains.com"},
    {"kw": "python", "name": "Python", "publisher": "Python 软件基金会",
     "site": "https://www.python.org/", "page": "https://www.python.org/downloads/windows/", "domains": "python.org"},
    {"kw": "node|nodejs", "name": "Node.js", "publisher": "OpenJS 基金会",
     "site": "https://nodejs.org/", "page": "https://nodejs.org/zh-cn/download/", "domains": "nodejs.org"},
    {"kw": "git", "name": "Git", "publisher": "Git 社区",
     "site": "https://git-scm.com/", "page": "https://git-scm.com/downloads", "domains": "git-scm.com,github.com"},
    {"kw": "photoshop|ps", "name": "Adobe Photoshop", "publisher": "Adobe",
     "site": "https://www.adobe.com/cn/products/photoshop.html", "page": "https://www.adobe.com/cn/products/photoshop.html", "domains": "adobe.com"},
    {"kw": "autocad|cad", "name": "AutoCAD", "publisher": "Autodesk",
     "site": "https://www.autodesk.com.cn/products/autocad/overview", "page": "https://www.autodesk.com.cn/products/autocad/overview", "domains": "autodesk.com"},
    {"kw": "wps|office|办公", "name": "WPS Office", "publisher": "金山办公",
     "site": "https://www.wps.cn/", "page": "https://www.wps.cn/product/wpslinux/", "domains": "wps.cn,kingsoft.com"},
    {"kw": "钉钉|dingtalk", "name": "钉钉", "publisher": "阿里巴巴",
     "site": "https://www.dingtalk.com/", "page": "https://www.dingtalk.com/", "domains": "dingtalk.com,alibaba.com"},
    {"kw": "飞书|feishu|lark", "name": "飞书", "publisher": "字节跳动",
     "site": "https://www.feishu.cn/", "page": "https://www.feishu.cn/download", "domains": "feishu.cn"},
    {"kw": "vlc", "name": "VLC", "publisher": "VideoLAN",
     "site": "https://www.videolan.org/", "page": "https://www.videolan.org/vlc/download-windows.html", "domains": "videolan.org"},
    {"kw": "potplayer", "name": "PotPlayer", "publisher": "Daum",
     "site": "https://potplayer.daum.net/", "page": "https://potplayer.daum.net/", "domains": "daum.net"},
    {"kw": "steam", "name": "Steam", "publisher": "Valve",
     "site": "https://store.steampowered.com/", "page": "https://store.steampowered.com/about/", "domains": "steampowered.com"},
    {"kw": "vmware|virtualbox|qemu", "name": "虚拟机软件", "publisher": "",
     "site": "", "page": "", "domains": "vmware.com,virtualbox.org"},
]


def _clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _fetch(url: str, timeout: int = TIMEOUT) -> tuple[str, str]:
    """返回 (文本, 最终URL)。"""
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(400_000)
        final = resp.geturl()
    enc = "utf-8"
    m = re.search(rb"charset=[\"']?([\w-]+)", raw[:2000], re.I)
    if m:
        enc = m.group(1).decode("ascii", "ignore")
    try:
        return raw.decode(enc, "replace"), final
    except LookupError:
        return raw.decode("utf-8", "replace"), final


_ICON_CACHE: dict[str, str] = {}


def _parse_icon_url(page_html: str, base_url: str) -> str:
    """从页面里解析最大的站点图标地址。

    按 sizes 选最大者；apple-touch-icon 通常 180x180、明显更清晰，优先取。
    返回单个最合适的 URL（高清优先）。
    """
    best_score = -1
    best = ""
    for m in re.finditer(r"<link\b[^>]*>", page_html or "", re.I):
        tag = m.group(0)
        hm = re.search(r"href\s*=\s*[\"']([^\"']+)[\"']", tag, re.I)
        if not hm:
            continue
        rel = re.search(r"rel\s*=\s*[\"']([^\"']+)[\"']", tag, re.I)
        rel = (rel.group(1).lower() if rel else "")
        is_apple = "apple-touch-icon" in rel
        is_icon = "icon" in rel
        if not (is_apple or is_icon):
            continue
        sm = re.search(r"sizes\s*=\s*[\"'](\d+)x?\d*[\"']", tag, re.I)
        size = int(sm.group(1)) if sm else 0
        # apple-touch-icon 默认视作 180；带 sizes 的按数值；无标注的 icon 视作 32
        score = (size if size else (180 if is_apple else 32))
        if is_apple and not size:
            score = 180
        if score > best_score:
            best_score = score
            best = urllib.parse.urljoin(base_url, html.unescape(hm.group(1)))
    if best:
        return best
    om = re.search(r'<meta[^>]+(?:property|name)=["\']og:image["\'][^>]+content=["\']([^"\']+)', page_html or "", re.I)
    if om:
        return urllib.parse.urljoin(base_url, html.unescape(om.group(1)))
    return ""


def _fetch_icon(url: str, timeout: int = 6) -> str:
    """抓取图标字节并转成 data URL；失败返回空串。"""
    if not url:
        return ""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(600_000)
            ctype = (resp.headers.get("Content-Type") or "").lower()
        # 达到读取上限说明图片被截断或过大，跳过（回退到站点 favicon）
        if not raw or len(raw) >= 600_000:
            return ""
        if raw[:8] == b"\x89PNG\r\n\x1a\n":
            mime = "image/png"
        elif raw[:3] == b"\xff\xd8\xff":
            mime = "image/jpeg"
        elif raw[:4] == b"GIF8":
            mime = "image/gif"
        elif raw[:4] == b"\x00\x00\x01\x00":
            mime = "image/x-icon"
        elif "svg" in ctype or b"<svg" in raw[:400].lower():
            mime = "image/svg+xml"
        elif "image" not in ctype:
            return ""
        else:
            mime = "image/png" if "png" in ctype else "image/x-icon"
        return "data:" + mime + ";base64," + base64.b64encode(raw).decode("ascii")
    except Exception:
        return ""


def _icon_for_candidate(c: dict[str, Any]) -> str:
    """取候选的软件图标：优先页面解析出的地址，再回退域名 favicon。"""
    dom = str(c.get("source") or "")
    cache_key = dom or str(c.get("source_url") or "")
    if cache_key in _ICON_CACHE:
        return _ICON_CACHE[cache_key]
    urls: list[str] = []
    if c.get("_icon_url"):
        urls.append(str(c["_icon_url"]))
    if dom:
        # 优先大尺寸图标（apple-touch-icon 通常 180px），再回退 favicon
        urls.append("https://" + dom + "/apple-touch-icon.png")
        urls.append("https://" + dom + "/favicon.ico")
    icon = ""
    for u in urls[:3]:
        icon = _fetch_icon(u)
        if icon:
            break
    _ICON_CACHE[cache_key] = icon
    return icon


def _search(query: str) -> list[dict[str, str]]:
    url = "https://www.bing.com/search?q=" + urllib.parse.quote(query) + "&setlang=zh-CN&cc=CN"
    page, _ = _fetch(url)
    blocks = re.findall(r'<li class="b_algo".*?</li>', page, re.S)
    out: list[dict[str, str]] = []
    for b in blocks[:8]:
        am = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', b, re.S)
        if not am:
            continue
        href, title = am.group(1), _clean(am.group(2))
        pm = re.search(r"<p[^>]*>(.*?)</p>", b, re.S)
        snippet = _clean(pm.group(1)) if pm else ""
        out.append({"title": title, "snippet": snippet, "url": href})
    return out


def _domain(url: str) -> str:
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


def _match_official(query: str) -> dict[str, str] | None:
    q = query.lower()
    for item in OFFICIAL:
        for kw in item["kw"].split("|"):
            kw = kw.strip()
            if not kw:
                continue
            if (kw.startswith("^") and re.search(kw, q)) or (not kw.startswith("^") and kw in q):
                return item
    return None


def _is_installer_url(url: str) -> bool:
    path = urllib.parse.urlparse(url).path.lower()
    return path.endswith((".exe", ".msi")) or ".exe?" in url.lower() or ".msi?" in url.lower()


def _filename_from(url: str, fallback: str) -> str:
    path = urllib.parse.urlparse(url).path
    name = os.path.basename(urllib.parse.unquote(path))
    if not name or not re.search(r"\.(exe|msi)$", name, re.I):
        name = re.sub(r'[\\/:*?"<>|]', "", fallback).strip() or "software"
        name += ".exe"
    return name[:120]


def _extract_links(page_html: str, base_url: str, prefer_domains: set[str]) -> list[str]:
    """从页面里提取 exe/msi 下载直链，官网域名优先。"""
    links: list[str] = []
    for m in re.finditer(r'''(?:href|src|data-url|url)\s*=\s*["']([^"']+)["']''', page_html, re.I):
        raw = html.unescape(m.group(1)).strip()
        if not raw or raw.startswith(("javascript:", "data:", "#")):
            continue
        full = urllib.parse.urljoin(base_url, raw)
        if _is_installer_url(full):
            links.append(full)
    # 内联 JSON 里的直链（如 "url":"https://.../xxx.exe"）
    for m in re.finditer(r'https?://[^\s"\'<>]+\.(?:exe|msi)(?:\?[^\s"\'<>]*)?', page_html, re.I):
        links.append(html.unescape(m.group(0)))
    seen: set[str] = set()
    uniq: list[str] = []
    for u in links:
        if u not in seen:
            seen.add(u)
            uniq.append(u)
    # 域名命中优先
    uniq.sort(key=lambda u: 0 if _domain(u) in prefer_domains else 1)
    return uniq[:6]


def find_software(query: str) -> dict[str, Any]:
    """联网检索软件，返回可供下载的候选列表。"""
    result: dict[str, Any] = {"ok": False, "candidates": [], "note": "", "query": query}
    q = (query or "").strip()
    if not q:
        result["note"] = "请输入软件名称"
        return result
    official = _match_official(q)
    socket.setdefaulttimeout(TIMEOUT)
    pages: list[dict[str, str]] = []
    errors: list[str] = []
    queries = [f"{q} 官方下载", f"{q} 官网 安装包下载"]
    for query_item in queries:
        try:
            pages.extend(_search(query_item))
        except Exception as exc:  # noqa: BLE001
            errors.append(type(exc).__name__)
        if len(pages) >= 6:
            break
    # 去重
    seen: set[str] = set()
    uniq: list[dict[str, str]] = []
    for p in pages:
        k = p.get("url") or p.get("title")
        if k and k not in seen:
            seen.add(k)
            uniq.append(p)

    candidates: list[dict[str, Any]] = []
    domains = set((official or {}).get("domains", "").split(",")) if official else set()
    domains = {d.strip() for d in domains if d.strip()}

    # 1) 官方入口（来源最可靠）置顶
    if official and official.get("page"):
        candidates.append({
            "name": official["name"],
            "publisher": official.get("publisher", ""),
            "title": official["name"] + " 官网下载页",
            "page_url": official["page"],
            "direct_url": "",
            "source": _domain(official["page"]),
            "source_url": official.get("site") or official["page"],
            "official": True,
            "note": "已识别的官方下载入口，点下载时自动尝试解析安装包直链",
        })

    # 2) 搜索结果候选
    for p in uniq:
        url = p.get("url") or ""
        dom = _domain(url)
        is_official_dom = bool(dom and any(dom == d or dom.endswith("." + d) for d in domains))
        direct = _is_installer_url(url)
        candidates.append({
            "name": official["name"] if official else _clean_title_to_name(p.get("title", "")) or q,
            "publisher": official.get("publisher", "") if official else "",
            "title": p.get("title", ""),
            "page_url": "" if direct else url,
            "direct_url": url if direct else "",
            "source": dom,
            "source_url": url,
            "official": is_official_dom,
            "note": ("官网域名，来源可靠" if is_official_dom else
                     ("直链安装包，下载后请核对数字签名" if direct else
                      "第三方网页，请核对来源后再下载")),
        })

    # 3) 对官方页面/前几个来源页解析直链 + 站点图标（最多 4 个，避免太慢）
    for c in candidates[:4]:
        target = c.get("direct_url") or c.get("page_url")
        if not target or _is_installer_url(target):
            continue
        try:
            page_html, final = _fetch(target)
            links = _extract_links(page_html, final, domains)
            if links:
                c["direct_url"] = links[0]
                c["note"] += "；已解析出下载直链"
            icon_url = _parse_icon_url(page_html, final)
            if icon_url:
                c["_icon_url"] = icon_url
        except Exception:
            pass

    # 去重：同一 URL 只留一条
    seen_url: set[str] = set()
    final_candidates: list[dict[str, Any]] = []
    for c in candidates:
        key = c.get("direct_url") or c.get("page_url") or c.get("source_url")
        if key and key in seen_url:
            continue
        if key:
            seen_url.add(key)
        final_candidates.append(c)

    final_candidates = final_candidates[:8]

    # 4) 为每个候选抓取图标（并发，短超时；抓不到时前端用首字母兜底）
    icon_threads: list[threading.Thread] = []
    for c in final_candidates:
        def _worker(cand: dict[str, Any] = c) -> None:
            cand["icon"] = _icon_for_candidate(cand)
        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        icon_threads.append(t)
    for t in icon_threads:
        t.join(timeout=7)

    result["candidates"] = final_candidates
    result["ok"] = bool(final_candidates)
    if not final_candidates:
        result["note"] = ("联网检索未返回结果" +
                          ("（" + "、".join(errors[:2]) + "）" if errors else "") +
                          "；请检查网络或换个关键词。")
    else:
        result["note"] = "已按来源可靠性排序；官网入口优先。下载只保存到离线包目录，不会自动安装。"
    return result


def _clean_title_to_name(title: str) -> str:
    """把搜索标题粗略清洗成软件名（保守，拿不准就留空）。"""
    s = re.split(r"[-_|—–\s]+(?:官网|官方|下载|最新版|免费|中文版)", title or "")[0]
    s = re.sub(r"^(?:下载|官网|官方)\s*", "", s).strip()
    return s[:40] if 1 < len(s) <= 40 else ""


def resolve_download(candidate: dict[str, Any]) -> str:
    """得到可下载的安装包直链；失败返回空串。"""
    direct = str(candidate.get("direct_url") or "")
    if direct and _is_installer_url(direct):
        return direct
    page = str(candidate.get("page_url") or "")
    if page:
        try:
            page_html, final = _fetch(page)
            domains = {d.strip() for d in str(candidate.get("source") or "").split(".") if d.strip()}
            links = _extract_links(page_html, final, domains)
            if links:
                return links[0]
        except Exception:
            pass
    return ""


def _download_one(candidate: dict[str, Any], dest_dir: str,
                  progress: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    name = str(candidate.get("name") or "软件")[:60]
    try:
        if not os.path.isdir(dest_dir):
            os.makedirs(dest_dir, exist_ok=True)
        url = resolve_download(candidate)
        if not url:
            return {"name": name, "ok": False, "error": "未能解析出安装包直链，请打开来源页手动下载"}
        filename = _filename_from(url, name)
        dest = os.path.join(dest_dir, filename)
        # 同名文件加序号，避免覆盖
        if os.path.exists(dest):
            stem, ext = os.path.splitext(filename)
            i = 2
            while os.path.exists(os.path.join(dest_dir, f"{stem}({i}){ext}")):
                i += 1
            dest = os.path.join(dest_dir, f"{stem}({i}){ext}")
        req = urllib.request.Request(url, headers={"User-Agent": UA,
                                                   "Referer": str(candidate.get("page_url") or url)})
        tmp = dest + ".part"
        total = 0
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype:
                return {"name": name, "ok": False,
                        "error": "该链接返回网页而非安装包，请打开来源页手动下载"}
            with open(tmp, "wb") as f:
                while True:
                    chunk = resp.read(1024 * 256)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_BYTES:
                        f.close()
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass
                        return {"name": name, "ok": False, "error": "文件超过 2GB 上限，已停止下载"}
                    f.write(chunk)
        os.replace(tmp, dest)
        return {"name": name, "ok": True, "path": dest,
                "note": "已下载到离线包目录：" + os.path.basename(dest),
                "url": url}
    except Exception as exc:  # noqa: BLE001
        return {"name": name, "ok": False, "error": f"下载失败：{type(exc).__name__} {exc}"}


def download_queue(candidates: list[dict[str, Any]], dest_dir: str) -> str:
    """启动下载队列，返回任务 ID（复用 engine 的任务轮询机制）。"""
    tid = engine.new_task(len(candidates))

    def worker() -> None:
        for candidate in candidates:
            engine.update_task(tid, _download_one(candidate, dest_dir))

    threading.Thread(target=worker, daemon=True).start()
    return tid
