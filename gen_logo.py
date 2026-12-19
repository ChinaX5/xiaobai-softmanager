# -*- coding: utf-8 -*-
"""生成「应用矩阵」LOGO 的 SVG（用户选定方向）。
语义：圆角方块 = 应用容器；四个负形圆角格 = 众多软件，整齐收纳 = 集中管理。
手法：实心靛蓝体块 + 顶部光泽 + 负形挖空（露出页面背景，深浅主题自动适配）。
纯几何、无闪电、无品牌元素、无外底板。

- logo.svg      : 母版，供无头浏览器透明渲染 logo_master.png -> ico
- logo_dark.svg : 保留（内容与母版一致；负形天然适配深色，无需另配）
"""
from pathlib import Path

BASE = Path(__file__).resolve().parent

# 四个应用格（对称：15 边距 + 30 格 + 6 间距 + 30 格 + 15 边距 = 96）
CELLS = (
    (27, 27), (63, 27),
    (27, 63), (63, 63),
)


def build_svg() -> str:
    cells = "\n".join(
        f'  <rect x="{x}" y="{y}" width="30" height="30" rx="9" fill="#000"/>'
        for x, y in CELLS
    )
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 120 120">
<defs>
  <linearGradient id="lgGear" x1="0" y1="0" x2="0.3" y2="1">
    <stop offset="0" stop-color="#6d8eff"/><stop offset="1" stop-color="#2b45ab"/>
  </linearGradient>
  <linearGradient id="lgGloss" x1="0" y1="0" x2="0" y2="1">
    <stop offset="0" stop-color="#ffffff" stop-opacity=".28"/>
    <stop offset=".55" stop-color="#ffffff" stop-opacity="0"/>
  </linearGradient>
  <mask id="lgCells">
    <rect x="12" y="12" width="96" height="96" rx="27" fill="#fff"/>
{cells}
  </mask>
</defs>
<rect x="12" y="12" width="96" height="96" rx="27" fill="url(#lgGear)" mask="url(#lgCells)"/>
<rect x="12" y="12" width="96" height="96" rx="27" fill="url(#lgGloss)" mask="url(#lgCells)"/>
</svg>
'''


if __name__ == "__main__":
    svg = build_svg()
    (BASE / "logo.svg").write_text(svg, encoding="utf-8")
    (BASE / "logo_dark.svg").write_text(svg, encoding="utf-8")
    print("已生成 logo.svg / logo_dark.svg（应用矩阵·负形四宫格）")
