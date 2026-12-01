# -*- coding: utf-8 -*-
"""品牌图形单一来源：各页侧栏左上角那个图标只从这里出，改图改这里再跑一遍。

为什么要有这个脚本
------------------
2026-11-20 用户反馈「每页的图标要统一，不要随便变」。16 个自建页 + 画布页各自手写
内联 SVG，一共散出 6 种图形（四宫格 / 文件夹 / 三横线 / 五角星 / 箭头 / 任务列表），
同一个产品在不同页面看着像不同的东西。逐个手改治不了根 —— 下一个新增页面还会再变一次。

所以：图形只有一份常量（BRAND_SVG），页面由脚本写入，`--check` 拦住手改
（`tests/test_core.py::test_brand_icon_is_uniform_across_pages` 每次门禁都会跑）。

图形定哪一版
------------
2026-11-20 22:27 用户定案：**五根波形柱**（B′）—— 不再保留三横线骨架，改用音频最通用的
波形语言：中柱最高、两侧递减、五档明暗，21px 下 0.3 秒读成「音频」。

这个位置试过五版，别再翻烧饼：
  ① 各页自己的功能 SVG（11-13 定案）→ 6 种图形，看着像六个产品；
  ② 统一成资产页那个**文件夹**（22:09 落盘过一版）→ 与「云海」无关，被否；
  ③ 三横线 + 轨外圆点（22:14 落盘）→ 21px 下圆点孤立成「三条线 + 一颗球」；
  ④ 三横线 + 贯穿播放头（22:30 落盘）→ 解决了孤立，但 21px 仍读成「清单 + 筛选」；
  ⑤ 本条（22:27 定案）→ 波形柱，唯一不需要附加元素就能认出音频的形状。

一并否决、不要重提：声波扩散（像 wifi）、单轨 + 进度头（像加号）、四轨时间线（像筛选器）、
音量阶梯（像文字段落）、双轨 + 播放头（像滑块）、三横线任何变体（骨架本身不传达音频）。

favicon（static/images/logo.png）与侧栏同构，用 `--icon` 从同一份几何重画：
标签页图标和侧栏方块是一个产品标识的两处露出，不该各长一样。

用法
----
    python scripts/brand_icon_sync.py           # 把各页统一成 BRAND_SVG（幂等）
    python scripts/brand_icon_sync.py --check    # 只校验；有页面不一致退出码 2
    python scripts/brand_icon_sync.py --icon     # 顺手按同一份几何重画 favicon
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
ICON_PNG = STATIC / "images" / "logo.png"

# 唯一来源。纯 currentColor，不写死任何底色（换主题不出白边/黑芯）。
#
# 图形：五根波形柱 —— 「云海」最直白的一眼识别，也是专业音频软件的通用语言。
#   · 五根不等高（6.8 / 13.2 / 18 / 10.8 / 4.8），中柱最高，两侧递减 → 有峰值节奏；
#   · 柱宽 2.6、圆头（r=w/2），间距 1.7：21px 下每根都独立，不会糊成一块灰；
#   · 五档 opacity（.5 / .72 / 1 / .8 / .45）→ 中柱实心，两侧退到背景，像一段被播到的波形。
#
# 为什么从「三横线」换成「波形柱」（22:27 用户定案 B′）：
#   三横线的骨架要加播放头才认得出音频，加圆点是「三条线 + 一颗球」、加竖线像「清单 + 筛选」；
#   波形柱不需要任何附加元素，21px 下 0.3 秒读成「音频」。代价是放弃原横线骨架，用户已确认。
BRAND_SVG = (
    '<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">'
    '<rect x="2.1" y="8.6" width="2.6" height="6.8" rx="1.3" fill="currentColor" opacity=".5"/>'
    '<rect x="6.4" y="5.4" width="2.6" height="13.2" rx="1.3" fill="currentColor" opacity=".72"/>'
    '<rect x="10.7" y="3" width="2.6" height="18" rx="1.3" fill="currentColor"/>'
    '<rect x="15" y="6.6" width="2.6" height="10.8" rx="1.3" fill="currentColor" opacity=".8"/>'
    '<rect x="19.3" y="9.6" width="2.6" height="4.8" rx="1.3" fill="currentColor" opacity=".45"/>'
    "</svg>"
)

# 两种品牌位：自建页 <div class="brand-logo">，画布页基线里的 <a class="h3-logo">
PATTERNS = (
    re.compile(r'(<div class="brand-logo">)(\s*)(<svg[\s\S]*?</svg>)'),
    re.compile(r'(<a class="h3-logo"[^>]*>)(\s*)(<svg[\s\S]*?</svg>)'),
)


def _norm(svg: str) -> str:
    """比形状不比排版：压掉所有空白，属性顺序不同算不一致（故意从严）。"""
    return re.sub(r"\s+", " ", svg).strip()


WANT = _norm(BRAND_SVG)


def pages() -> list[Path]:
    return sorted(p for p in STATIC.glob("*.html"))


def scan() -> tuple[list[tuple[Path, str]], list[tuple[Path, str]]]:
    """返回 (需要修的, 本来就对的)。"""
    todo, ok = [], []
    for page in pages():
        text = page.read_text(encoding="utf-8")
        hits = [m.group(3) for pat in PATTERNS for m in pat.finditer(text)]
        if not hits:
            continue
        if all(_norm(h) == WANT for h in hits):
            ok.append((page, hits[0]))
        else:
            todo.append((page, hits[0]))
    return todo, ok


def sync() -> int:
    changed = []
    for page in pages():
        text = page.read_text(encoding="utf-8")
        new = text
        for pat in PATTERNS:
            new = pat.sub(lambda m: m.group(1) + m.group(2) + BRAND_SVG, new)
        if new != text:
            page.write_text(new, encoding="utf-8")
            changed.append(page)
    for p in changed:
        print("[written] %s" % p.relative_to(ROOT))
    print("同步完成：改 %d 页。" % len(changed))
    return 0


def check() -> int:
    todo, ok = scan()
    if ok:
        print("[ok] %d 页已是同一图形" % len(ok))
    for page, svg in todo:
        print("[drift] %s\n        当前：%s" % (page.relative_to(ROOT), _norm(svg)[:120]))
    if todo:
        print("有 %d 页图形不一致：跑一次 `python scripts/brand_icon_sync.py` 再提交。" % len(todo))
        return 2
    return 0


def draw_icon(size: int = 256) -> "object":
    """按 BRAND_SVG 的几何重画 favicon（同一份 24 网格坐标，只换缩放与底色）。

    五根柱用实心 + 对应 alpha，与侧栏在 21px 下看到的层次一致。
    """
    from PIL import Image, ImageDraw

    k = size / 24.0                       # 24 网格 → 像素
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    def px(v: float) -> float:
        return v * k

    r = int(round(px(2.4)))
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=r, fill=(21, 22, 27, 255))
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=r,
                        outline=(255, 255, 255, 40), width=max(1, int(round(px(0.12)))))

    def bar(x, y, h, alpha):
        d.rounded_rectangle([px(x), px(y), px(x + 2.6), px(y + h)],
                            radius=px(1.3), fill=(255, 255, 255, alpha))

    bar(2.1, 8.6, 6.8, 128)
    bar(6.4, 5.4, 13.2, 184)
    bar(10.7, 3.0, 18.0, 255)
    bar(15.0, 6.6, 10.8, 204)
    bar(19.3, 9.6, 4.8, 115)
    return img


def write_icon() -> int:
    img = draw_icon(256)
    ICON_PNG.parent.mkdir(parents=True, exist_ok=True)
    img.save(ICON_PNG)
    print("[icon] %s（256×256）" % ICON_PNG.relative_to(ROOT))
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="品牌图形单一来源同步")
    ap.add_argument("--check", action="store_true", help="只校验，不一致退出码 2")
    ap.add_argument("--icon", action="store_true", help="顺便按同一份几何重画 favicon")
    args = ap.parse_args(argv)

    code = check() if args.check else sync()
    if args.icon:
        write_icon()
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
