# -*- coding: utf-8 -*-
"""
enrich.py - 安装包信息联网补全（仅标准库）

用途：离线包扫描时，很多"快速安装包/绿色包"没有版本资源（ProductName 为空），
     文件名也常是乱码或"名字_数字串"。本模块用「本地识别规则 + 联网检索」
     尽力补全：标准名称、版本、发布者、分类、简介，并标注信息来源。

设计原则：
- 完全可选：网络不可用时，本地规则仍生效；联网失败不影响离线使用。
- 保守提取：只填能可靠识别的字段，拿不到就留空，不臆造。
- 来源透明：每个字段标注来源（local_rule / web / kept_original），
  并在 result['sources'] 给出检索到的链接供用户核实。
"""
from __future__ import annotations

import html
import re
import socket
import urllib.parse
import urllib.request
from typing import Any

TIMEOUT = 8
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

# 内置识别规则：(匹配关键词列表, 标准中文名, 发布者, 分类, 简介)
# 关键词同时匹配文件名与联网标题；用小写比对。
KNOWN_SOFTWARE: list[tuple[list[str], str, str, str, str]] = [
    (["jianying", "剪映", "capcut"], "剪映专业版", "字节跳动", "影音剪辑",
     "抖音官方推出的视频剪辑软件，支持剪辑、特效、字幕与配音。"),
    (["douyin", "抖音"], "抖音", "字节跳动", "影音娱乐", "短视频社交客户端。"),
    (["wechat", "微信", "weixin"], "微信", "腾讯", "社交通讯", "腾讯出品的即时通讯软件。"),
    (["qq"], "QQ", "腾讯", "社交通讯", "腾讯出品的即时通讯软件。"),
    (["chrome"], "Google Chrome", "Google", "浏览器", "谷歌出品的网页浏览器。"),
    (["edge"], "Microsoft Edge", "微软", "浏览器", "微软出品的网页浏览器。"),
    (["firefox"], "Firefox", "Mozilla", "浏览器", "开源网页浏览器。"),
    (["7zip", "7-zip"], "7-Zip", "Igor Pavlov", "系统工具", "开源压缩解压软件。"),
    (["winrar"], "WinRAR", "RARlab", "系统工具", "压缩包管理软件。"),
    (["bandzip", "bandizip"], "Bandizip", "Bandisoft", "系统工具", "快速压缩解压软件。"),
    (["vscode", "code"], "Visual Studio Code", "微软", "开发工具", "轻量代码编辑器。"),
    (["pycharm"], "PyCharm", "JetBrains", "开发工具", "Python 集成开发环境。"),
    (["idea", "intellij"], "IntelliJ IDEA", "JetBrains", "开发工具", "Java 集成开发环境。"),
    (["git"], "Git", "Git 社区", "开发工具", "分布式版本控制系统。"),
    (["node"], "Node.js", "OpenJS 基金会", "开发工具", "JavaScript 运行环境。"),
    (["python"], "Python", "Python 软件基金会", "开发工具", "Python 解释器。"),
    (["java", "jdk"], "Java JDK", "Oracle", "开发工具", "Java 开发工具包。"),
    (["photoshop", "ps"], "Adobe Photoshop", "Adobe", "设计图像", "专业图像处理软件。"),
    (["illustrator", "ai"], "Adobe Illustrator", "Adobe", "设计图像", "矢量图形设计软件。"),
    (["autocad", "cad"], "AutoCAD", "Autodesk", "设计工程", "计算机辅助设计软件。"),
    (["office", "wps"], "WPS Office", "金山办公", "办公软件", "办公软件套件。"),
    (["foxmail"], "Foxmail", "腾讯", "办公软件", "邮件客户端。"),
    (["dingtalk", "钉钉"], "钉钉", "阿里巴巴", "办公软件", "企业协作办公平台。"),
    (["feishu", "lark", "飞书"], "飞书", "字节跳动", "办公软件", "企业协作办公平台。"),
    (["spotify"], "Spotify", "Spotify", "影音娱乐", "在线音乐平台。"),
    (["vlc"], "VLC", "VideoLAN", "影音娱乐", "开源多媒体播放器。"),
    (["potplayer"], "PotPlayer", "Daum", "影音娱乐", "多功能媒体播放器。"),
    (["steam"], "Steam", "Valve", "游戏", "游戏发行平台。"),
    (["qemu", "vmware", "virtualbox"], "虚拟机软件", "—", "系统工具", "虚拟化软件。"),
]

# 分类关键词（用于从文件名/标题判断分类，即使不在 KNOWN 库）
_CATEGORY_HINTS = [
    (["浏览器", "browser", "chrome", "edge", "firefox"], "浏览器"),
    (["剪辑", "video", "剪映", "capcut", "pr", "premiere"], "影音剪辑"),
    (["播放", "player", "音乐", "music", "影音"], "影音娱乐"),
    (["办公", "office", "wps", "文档", "pdf"], "办公软件"),
    (["开发", "code", "ide", "编程", "dev", "git"], "开发工具"),
    (["设计", "design", "photo", "图像", "绘图", "cad"], "设计图像"),
    (["压缩", "zip", "rar", "解压"], "系统工具"),
    (["安全", "杀毒", "antivirus", "防火墙"], "安全软件"),
    (["游戏", "game", "steam"], "游戏"),
    (["输入", "输入法", "ime"], "系统工具"),
    (["通讯", "聊天", "im", "社交", "微信", "qq"], "社交通讯"),
]


def _clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _fetch(url: str, timeout: int = TIMEOUT) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(300_000)
    enc = "utf-8"
    m = re.search(rb"charset=[\"']?([\w-]+)", raw[:2000], re.I)
    if m:
        enc = m.group(1).decode("ascii", "ignore")
    try:
        return raw.decode(enc, "replace")
    except LookupError:
        return raw.decode("utf-8", "replace")


def _search(query: str) -> list[dict[str, str]]:
    """Bing 中文搜索，返回 [{title, snippet, url}]。"""
    url = "https://www.bing.com/search?q=" + urllib.parse.quote(query) + "&setlang=zh-CN&cc=CN"
    page = _fetch(url)
    blocks = re.findall(r'<li class="b_algo".*?</li>', page, re.S)
    out: list[dict[str, str]] = []
    for b in blocks[:6]:
        am = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', b, re.S)
        if not am:
            continue
        href, title = am.group(1), _clean(am.group(2))
        pm = re.search(r"<p[^>]*>(.*?)</p>", b, re.S)
        snippet = _clean(pm.group(1)) if pm else ""
        out.append({"title": title, "snippet": snippet, "url": href})
    return out


def infer_name(filename: str, current_name: str = "") -> tuple[str, str]:
    """从文件名清洗出更可读的名称。返回 (清洗后名称, 用于检索的关键词)。"""
    stem = re.sub(r"\.(exe|msi)$", "", filename or "", flags=re.I)
    # 去掉常见的"名字_数字串""名字-数字串"后缀（快速安装包特征）
    stem = re.sub(r"[-_]\d{6,}$", "", stem)
    stem = re.sub(r"[-_](v?\d+(\.\d+){1,3})", "", stem, flags=re.I)
    stem = re.sub(r"[-_](x64|x86|64bit|32bit|setup|installer|portable|cn|zh|full|lite)$", "", stem, flags=re.I)
    stem = re.sub(r"[-_]+", " ", stem).strip()
    # 若当前名比文件名更可读（含中文），优先当前名
    kw = stem or (current_name or "")
    return stem, kw


def match_known(text: str) -> dict[str, Any] | None:
    """在本地规则库里匹配，返回可补全字段。"""
    low = (text or "").lower()
    for keywords, std_name, publisher, category, desc in KNOWN_SOFTWARE:
        for kw in keywords:
            if kw in low:
                return {
                    "name": std_name, "publisher": publisher,
                    "category": category, "description": desc,
                    "matched": kw,
                }
    return None


def guess_category(text: str) -> str:
    low = (text or "").lower()
    for keywords, category in _CATEGORY_HINTS:
        if any(k in low for k in keywords):
            return category
    return ""


def _extract_version(text: str) -> str:
    """从文本里提取看起来像版本号的数字串（保守：至少两段）。"""
    # 优先 "v1.2.3" "版本 1.2.3" "1.2.3.4"
    m = re.search(r"(?:版本|version|v)?\s*(\d+\.\d+(?:\.\d+){0,3})", text, re.I)
    if m:
        v = m.group(1)
        # 排除年份、纯日期
        parts = v.split(".")
        if not (len(parts) == 2 and parts[0] in ("20", "19")):
            return v[:24]
    return ""


def enrich_package(pkg: dict[str, Any], do_web: bool = True) -> dict[str, Any]:
    """
    补全一个安装包的信息。返回：
      {ok, fields:{name,version,publisher,category,description}, sources:{...}, sources_list, note}
    fields 里只包含建议更新的非空字段；原值保留由前端决定。
    """
    result: dict[str, Any] = {
        "ok": False,
        "fields": {},
        "sources": {},
        "sources_list": [],
        "note": "",
    }
    filename = str(pkg.get("filename") or "")
    current_name = str(pkg.get("name") or "")
    cleaned, kw = infer_name(filename, current_name)
    # 检索关键词：优先本地规则命中词的中文名，其次清洗后文件名
    known = match_known(kw + " " + current_name + " " + filename)
    search_kw = ""
    if known:
        search_kw = known["name"]
        result["sources"]["name"] = "local_rule"
        result["fields"]["name"] = known["name"]
        if known["publisher"] and known["publisher"] != "—":
            result["sources"]["publisher"] = "local_rule"
            result["fields"]["publisher"] = known["publisher"]
        if known["category"]:
            result["sources"]["category"] = "local_rule"
            result["fields"]["category"] = known["category"]
        if known["description"]:
            result["sources"]["description"] = "local_rule"
            result["fields"]["description"] = known["description"]
    else:
        if cleaned and cleaned != current_name:
            result["sources"]["name"] = "local_rule"
            result["fields"]["name"] = cleaned
        search_kw = cleaned or current_name
        cat = guess_category(kw + " " + filename + " " + current_name)
        if cat:
            result["sources"]["category"] = "local_rule"
            result["fields"]["category"] = cat

    if not search_kw:
        result["note"] = "无法从文件名识别软件，建议在界面里手动填写名称。"
        result["ok"] = bool(result["fields"])
        return result

    if do_web:
        socket.setdefaulttimeout(TIMEOUT)
        queries = [
            f"{search_kw} 官方 最新版本 下载",
            f"{search_kw} 版本号 开发商",
        ]
        pages: list[dict[str, str]] = []
        errors: list[str] = []
        for q in queries:
            try:
                pages.extend(_search(q))
            except Exception as exc:  # noqa: BLE001
                errors.append(type(exc).__name__)
            if len(pages) >= 4:
                break
        # 去重
        seen: set[str] = set()
        uniq: list[dict[str, str]] = []
        for p in pages:
            k = p.get("url") or p.get("title")
            if k and k not in seen:
                seen.add(k)
                uniq.append(p)
        result["sources_list"] = uniq[:5]
        corpus = " ".join((p.get("title", "") + " " + p.get("snippet", "")) for p in uniq)
        if not uniq:
            result["note"] = ("联网检索未成功" +
                              ("（" + "、".join(errors[:2]) + "）" if errors else "") +
                              "；已应用本地识别结果。")
        else:
            # 版本：只在当前缺版本时补
            if not str(pkg.get("version") or "").strip():
                v = _extract_version(corpus)
                if v:
                    result["sources"]["version"] = "web"
                    result["fields"]["version"] = v
            # 发布者：本地规则没给且标题里出现公司关键词时补
            if "publisher" not in result["fields"]:
                for pub in ("字节跳动", "腾讯", "阿里", "微软", "Google", "Adobe", "金山", "JetBrains"):
                    if pub.lower() in corpus.lower():
                        result["sources"]["publisher"] = "web"
                        result["fields"]["publisher"] = pub
                        break
            # 简介：本地规则没给，用第一条摘要（截取）
            if "description" not in result["fields"]:
                snip = next((p.get("snippet", "") for p in uniq if p.get("snippet")), "")
                if snip:
                    result["sources"]["description"] = "web"
                    result["fields"]["description"] = snip[:120]
            result["note"] = ("已结合本地规则与联网资料补全；版本/发布者由搜索文本自动提取，"
                              "仅供参考，请以软件官网为准。")
    result["ok"] = bool(result["fields"])
    return result


if __name__ == "__main__":
    import json
    import sys
    name = sys.argv[1] if len(sys.argv) > 1 else "Jianying_35163975901722.exe"
    print(json.dumps(enrich_package({"filename": name, "name": name}),
                     ensure_ascii=False, indent=2)[:3000])
