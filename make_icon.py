# -*- coding: utf-8 -*-
"""从正式 LOGO 母版生成多尺寸 exe 图标。
母版 logo_master.png 由 logo.svg（应用矩阵：实心圆角方块 + 四宫格负形）经无头浏览器
透明渲染得到。LOGO 表达「众多软件整齐收纳 = 集中管理」，无闪电、无底框、无百帮客元素。
百帮客品牌标识独立放界面右上角名称旁，不进入应用 LOGO / ico。仅依赖 Pillow（构建期工具）。"""
from pathlib import Path
from PIL import Image

BASE = Path(__file__).resolve().parent
OUT = BASE / "小百软件管家.ico"
MASTER = BASE / "logo_master.png"
SIZES = [16, 24, 32, 48, 64, 96, 128, 256]


def main():
    master = Image.open(MASTER).convert("RGBA")
    # 用最大尺寸作为源，交给 Pillow 一次性重采样出全部尺寸
    base = master.resize((SIZES[-1], SIZES[-1]), Image.LANCZOS)
    base.save(OUT, format="ICO", sizes=[(s, s) for s in SIZES])
    check = Image.open(OUT)
    print("已生成:", OUT)
    print("包含尺寸:", sorted(check.ico.sizes()))
    print("来源: logo_master.png （应用矩阵·四宫格负形）")


if __name__ == "__main__":
    main()
