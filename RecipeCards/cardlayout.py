"""单张卡片的排版：主题、文字换行、内容流式分卡、自动字号。

内部坐标单位：1 mm = 100（U）。绘制时调用方负责把 painter 缩放到这个单位。
"""
from __future__ import annotations

import math
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QFontMetricsF,
                           QPainter, QPainterPath, QPen, QTextLayout,
                           QTextOption)

from .model import Recipe, Settings, parse_ingredients, parse_lines

U = 100.0                 # 1 mm = 100 单位
PT = 25.4 / 72.0 * U      # 1 pt = 35.28 单位
EPS = 0.5


# ------------------------------------------------------------------ 主题 ----
SANS = ("Microsoft YaHei UI", "Microsoft YaHei", "微软雅黑", "DengXian", "等线",
        "PingFang SC", "Noto Sans CJK SC", "Noto Sans SC", "Source Han Sans SC",
        "WenQuanYi Micro Hei", "SimHei", "黑体")
SERIF = ("SimSun", "宋体", "NSimSun", "新宋体", "Songti SC", "STSong", "华文宋体",
         "Noto Serif CJK SC", "Noto Serif SC", "Source Han Serif SC", "AR PL UMing CN")
KAI = ("KaiTi", "楷体", "STKaiti", "华文楷体", "Kaiti SC", "AR PL UKai CN", "LXGW WenKai",
       "霞鹜文楷", "Noto Serif CJK SC", "SimSun", "宋体")
# 思源宋体 / Noto Serif：笔画粗细适中，白纸上印出来比宋体饱满；没有就退回宋体
FINE_SERIF = ("Noto Serif SC", "Source Han Serif SC", "Source Han Serif CN", "思源宋体",
              "思源宋体 CN", "Noto Serif CJK SC", "Songti SC") + SERIF
FINE_SERIF_TITLE = ("Noto Serif SC Medium", "Source Han Serif SC Medium", "Source Han Serif CN Medium",
                    "思源宋体 CN Medium", "Noto Serif CJK SC Medium") + FINE_SERIF


@dataclass(frozen=True)
class Theme:
    key: str
    name: str
    title_fonts: tuple
    body_fonts: tuple
    title_bold: bool
    title_scale: float
    align: str            # 标题区对齐：left / center
    accent: str
    text: str
    muted: str
    line: str
    border: str           # none / rounded / double
    numbers: str          # filled / outline / plain
    heading: str          # rule / center / tag
    bullet: str           # dot / diamond / dash
    heading_spacing: int = 100   # 小标题字距（百分比）
    grid: bool = False           # 横线稿纸模式：文字落在横线上（索引卡）
    leaders: bool = True         # 原料名和用量之间的点状引导线
    red: str = ""                # 索引卡顶部红线颜色
    title_spacing: int = 100     # 标题字距（百分比）
    emphasis: str = "bold"       # 小标题/序号/分组的强调方式：bold = 加粗；medium = 用标题字体的中等字重


THEMES: dict[str, Theme] = {
    "index": Theme("index", "索引卡 · 手写（拔叔风）", KAI, KAI, False, 1.9, "left",
                   "#7A1C1C", "#1E1A17", "#5E544C", "#9DC0DE",
                   "none", "plain", "plain", "dash", 100,
                   grid=True, leaders=False, red="#D2605A"),
    # 白纸专用：不画横线和边框，靠留白、衬线字和一种暗酒红撑起版面，像高级餐厅的菜单
    "elegant": Theme("elegant", "雅致菜单（白纸推荐）", FINE_SERIF_TITLE, FINE_SERIF, False, 2.0,
                     "center", "#6E1E24", "#211E1C", "#7A716A", "#DDD6CE",
                     "none", "plain", "rule", "dash", 125,
                     leaders=False, title_spacing=112, emphasis="medium"),
    "classic": Theme("classic", "经典简约", SANS, SANS, True, 1.85, "left",
                     "#B4452B", "#222222", "#777777", "#D4D4D4",
                     "none", "filled", "rule", "dot"),
    "vintage": Theme("vintage", "复古手札（衬线 + 楷体）", KAI, SERIF, False, 2.15, "center",
                     "#6B1E1E", "#2A211B", "#7A6A5E", "#C7B6A4",
                     "double", "plain", "center", "diamond", 130),
    "fresh": Theme("fresh", "清新绿意", SANS, SANS, True, 1.8, "left",
                   "#3B7A57", "#22302A", "#6C7C73", "#CADCD1",
                   "rounded", "outline", "tag", "dot"),
    "ink": Theme("ink", "黑白省墨", SANS, SANS, True, 1.75, "left",
                 "#111111", "#111111", "#555555", "#B0B0B0",
                 "none", "plain", "rule", "dash"),
}


_families_cache: set[str] | None = None


def available_families() -> set[str]:
    global _families_cache
    if _families_cache is None:
        _families_cache = set(QFontDatabase.families())
    return _families_cache


def resolve_family(candidates, override: str = "") -> str:
    fams = available_families()
    if override and override in fams:
        return override
    for c in candidates:
        if c in fams:
            return c
    return QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont).family()


def make_font(family: str, pt: float, bold: bool = False, spacing: int = 100) -> QFont:
    f = QFont(family)
    f.setPixelSize(max(1, int(round(pt * PT))))
    f.setBold(bold)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    if spacing != 100:
        f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, spacing)
    return f


# ------------------------------------------------------------ 文字段落 ----
class Para:
    """一段已经按宽度换好行的文字。"""

    def __init__(self, text: str, font: QFont, width: float,
                 align=Qt.AlignmentFlag.AlignLeft, pitch: float = 1.45,
                 pitch_abs: float | None = None, baseline: float | None = None):
        self.font = font
        self.px = font.pixelSize()
        self.pitch = pitch_abs if pitch_abs else self.px * pitch
        self.baseline = baseline      # 基线距行框顶部的距离；None = 垂直居中
        self.width = width
        self.layout = QTextLayout(text, font)
        opt = QTextOption()
        opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        opt.setAlignment(align)
        opt.setUseDesignMetrics(True)
        self.layout.setTextOption(opt)
        self.lines = []
        self.layout.beginLayout()
        y = 0.0
        while True:
            line = self.layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(max(1.0, width))
            line.setPosition(QPointF(0, y))
            y += line.height()
            self.lines.append(line)
        self.layout.endLayout()
        if not text:
            self.lines = []

    @property
    def n(self) -> int:
        return len(self.lines)

    @property
    def height(self) -> float:
        return self.n * self.pitch

    def line_width(self, i: int) -> float:
        return self.lines[i].naturalTextWidth()

    def max_width(self) -> float:
        return max((l.naturalTextWidth() for l in self.lines), default=0.0)

    def draw_line(self, p: QPainter, i: int, x: float, top: float):
        """把第 i 行画在以 top 为顶的行框里（行框高 = pitch，文字垂直居中）。"""
        line = self.lines[i]
        if self.baseline is not None:
            dy = top + self.baseline - line.ascent() - line.position().y()
        else:
            dy = top + (self.pitch - line.height()) / 2 - line.position().y()
        line.draw(p, QPointF(x, dy))

    def line_center(self, top: float) -> float:
        return top + self.pitch / 2

    def text_mid(self, top: float) -> float:
        """文字视觉中线（用来对齐项目符号、序号圆圈）。"""
        if self.baseline is not None:
            return top + self.baseline - self.px * 0.36
        return top + self.pitch / 2


# ------------------------------------------------------------------ 行 ----
@dataclass
class Row:
    h: float
    draw: Callable[[QPainter, float, float], None] | None = None
    space_before: float = 0.0
    keep_next: bool = False
    brk: bool = False          # 强制换面标记
    anchor: float | None = None  # 索引卡红线位置（相对行顶）


def _chains(rows: list[Row]) -> list[list[Row]]:
    out, cur = [], []
    for r in rows:
        if r.brk:
            if cur:
                out.append(cur)
                cur = []
            out.append([r])
            continue
        cur.append(r)
        if not r.keep_next:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def flow(rows: list[Row], avail_h: float, cont_row: Callable[[], Row]) -> list[list[tuple[Row, float]]]:
    """把行流式分配到若干“面”上。"""
    faces: list[list[tuple[Row, float]]] = []
    cur: list[tuple[Row, float]] = []
    state = {"y": 0.0, "content": False}

    def new_face():
        nonlocal cur
        faces.append(cur)
        cur = []
        cr = cont_row()
        cur.append((cr, 0.0))
        state["y"] = cr.h
        state["content"] = False

    def place(r: Row):
        sb = r.space_before if state["content"] else 0.0
        state["y"] += sb
        cur.append((r, state["y"]))
        state["y"] += r.h
        state["content"] = True

    def chain_height(chain, with_first_space):
        h = 0.0
        for k, r in enumerate(chain):
            if k > 0 or with_first_space:
                h += r.space_before
            h += r.h
        return h

    cont_h = cont_row().h
    for chain in _chains(rows):
        if chain[0].brk:
            if state["content"]:
                new_face()
            continue
        need = chain_height(chain, state["content"])
        if state["y"] + need <= avail_h + EPS:
            for r in chain:
                place(r)
            continue
        if state["content"] and cont_h + chain_height(chain, False) <= avail_h + EPS:
            new_face()
            for r in chain:
                place(r)
            continue
        # 整串放不下：逐行拆分
        for r in chain:
            sb = r.space_before if state["content"] else 0.0
            if state["content"] and state["y"] + sb + r.h > avail_h + EPS:
                new_face()
            place(r)
    faces.append(cur)
    return faces


# ---------------------------------------------------------- 菜谱 → 行 ----
class Fonts:
    def __init__(self, theme: Theme, s: Settings, pt: float):
        tf = resolve_family(theme.title_fonts, s.title_font if s.custom_fonts else "")
        bf = resolve_family(theme.body_fonts, s.body_font if s.custom_fonts else "")
        nf = resolve_family(SANS)
        self.pt = pt
        # 强调用的字体：加粗正文字体，或者不加粗、直接用标题字体（如思源宋体 Medium）
        ef, eb = (tf, False) if theme.emphasis == "medium" else (bf, True)
        self.body = make_font(bf, pt)
        self.body_b = make_font(ef, pt, bold=eb)
        self.small = make_font(bf, pt * 0.84)
        self.kicker = make_font(bf, pt * 0.86, spacing=110)
        self.heading = make_font(ef, pt * 1.04, bold=eb, spacing=theme.heading_spacing)
        self.title = make_font(tf, pt * theme.title_scale, bold=theme.title_bold,
                               spacing=theme.title_spacing)
        self.num = make_font(nf, pt * 0.74, bold=True)
        self.num_plain = make_font(ef, pt, bold=eb)


SECTION_NAMES = ("原料", "预处理", "制作流程", "小贴士")


class RecipeBuilder:
    def __init__(self, recipe: Recipe, s: Settings, theme: Theme, pt: float, width: float):
        self.r = recipe
        self.s = s
        self.t = theme
        self.f = Fonts(theme, s, pt)
        self.W = width
        self.em = self.f.body.pixelSize()
        self.c_accent = QColor(theme.accent)
        self.c_text = QColor(theme.text)
        self.c_muted = QColor(theme.muted)
        self.c_line = QColor(theme.line)
        self.align = (Qt.AlignmentFlag.AlignHCenter if theme.align == "center"
                      else Qt.AlignmentFlag.AlignLeft)
        self.grid = theme.grid
        self.G = self.em * 1.8          # 横线间距（9.5pt 时约 6 mm，接近真索引卡的 1/4 英寸）

    def P(self, text, font, width, align=Qt.AlignmentFlag.AlignLeft, pitch=1.45, lines=1) -> Para:
        """建段落：横线模式下行高固定为横线间距的整数倍，文字基线落在横线上方。"""
        if self.grid:
            ph = self.G * lines
            return Para(text, font, width, align, pitch_abs=ph, baseline=ph - 0.27 * self.G)
        return Para(text, font, width, align, pitch)

    def sp(self, v: float) -> float:
        """段落间距：横线模式下为 0，保证每一行都对齐横线。"""
        return 0.0 if self.grid else v

    # 小工具 ---------------------------------------------------------------
    def _pen(self, color: QColor, width_mm: float) -> QPen:
        pen = QPen(color)
        pen.setWidthF(width_mm * U)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        return pen

    def _para_rows(self, para: Para, color: QColor, x_off: float = 0.0,
                   first_space: float = 0.0, marker=None, keep: str = "auto") -> list[Row]:
        """把段落拆成逐行的 Row。marker(p, x, top) 只画在第一行。"""
        rows = []
        n = para.n
        for i in range(n):
            def draw(p, x, y, i=i):
                if i == 0 and marker:
                    marker(p, x, y)
                p.setPen(color)
                para.draw_line(p, i, x + x_off, y)
            if keep == "all":
                kn = i < n - 1
            elif keep == "none":
                kn = False
            else:  # 短段落整体不拆；长段落避免首行/末行孤行
                kn = (i < n - 1) if n <= 4 else (i == 0 or i == n - 2)
            rows.append(Row(para.pitch, draw, first_space if i == 0 else 0.0, kn))
        return rows

    # 标题区 ---------------------------------------------------------------
    def _meta_parts(self) -> list[str]:
        r = self.r
        meta = []
        if r.servings.strip():
            meta.append(f"份量 {r.servings.strip()}")
        if r.prep_time.strip():
            meta.append(f"准备 {r.prep_time.strip()}")
        if r.cook_time.strip():
            meta.append(f"烹饪 {r.cook_time.strip()}")
        return meta

    def header_rows(self) -> list[Row]:
        if self.grid:
            return self.header_rows_grid()
        rows: list[Row] = []
        r, f, W = self.r, self.f, self.W
        if r.category.strip():
            kp = Para(r.category.strip(), f.kicker, W, self.align, 1.35)
            rows += self._para_rows(kp, self.c_accent, keep="all")
        tp = Para(r.display_title, f.title, W, self.align, 1.22)
        for row in self._para_rows(tp, self.c_text, keep="all"):
            rows.append(row)
        meta = self._meta_parts()
        if meta:
            mp = Para("   ·   ".join(meta), f.small, W, self.align, 1.4)
            rows += self._para_rows(mp, self.c_muted, first_space=self.em * 0.15, keep="all")
        for row in rows:
            row.keep_next = True
        rows.append(self.header_rule())
        return rows

    def header_rows_grid(self) -> list[Row]:
        """索引卡：标题写在红线上方的两行高区域，红线下第一行写分类和用时。"""
        r, f, W = self.r, self.f, self.W
        rows: list[Row] = []
        tp = self.P(r.display_title, f.title, W, self.align, lines=2)
        rows += self._para_rows(tp, self.c_text, keep="all")
        rows.append(Row(0, None, 0, True, anchor=0.0))     # 红线
        parts = ([r.category.strip()] if r.category.strip() else []) + self._meta_parts()
        if parts:
            mp = self.P("  ·  ".join(parts), f.small, W, self.align)
            rows += self._para_rows(mp, self.c_muted, keep="all")
        for row in rows:
            row.keep_next = True
        rows[-1].keep_next = False
        return rows

    def header_rule(self) -> Row:
        t, W = self.t, self.W
        h = self.em * 1.0

        def draw(p: QPainter, x, y):
            ym = y + h * 0.5
            if t.border == "double" or t.key == "vintage":
                p.setPen(self._pen(self.c_accent, 0.28))
                p.drawLine(QPointF(x, ym - 0.35 * U), QPointF(x + W, ym - 0.35 * U))
                p.setPen(self._pen(self.c_accent, 0.1))
                p.drawLine(QPointF(x, ym + 0.35 * U), QPointF(x + W, ym + 0.35 * U))
                # 中间一颗菱形
                d = 1.1 * U
                cx = x + W / 2
                path = QPainterPath()
                path.moveTo(cx, ym - d)
                path.lineTo(cx + d * 1.4, ym)
                path.lineTo(cx, ym + d)
                path.lineTo(cx - d * 1.4, ym)
                path.closeSubpath()
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor("white"))
                p.drawRect(QRectF(cx - d * 2.4, ym - d, d * 4.8, d * 2))
                p.setBrush(self.c_accent)
                p.drawPath(path)
                p.setBrush(Qt.BrushStyle.NoBrush)
            elif t.key == "elegant":
                # 居中一小段细线，中间一颗小菱形：—— ◆ ——
                half = min(W * 0.5, 15 * U)
                cx = x + W / 2
                d = 0.75 * U
                gap = d * 1.4 + 1.2 * U
                p.setPen(self._pen(self.c_accent, 0.12))
                p.drawLine(QPointF(cx - half, ym), QPointF(cx - gap, ym))
                p.drawLine(QPointF(cx + gap, ym), QPointF(cx + half, ym))
                path = QPainterPath()
                path.moveTo(cx, ym - d)
                path.lineTo(cx + d * 1.4, ym)
                path.lineTo(cx, ym + d)
                path.lineTo(cx - d * 1.4, ym)
                path.closeSubpath()
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(self.c_accent)
                p.drawPath(path)
                p.setBrush(Qt.BrushStyle.NoBrush)
            elif t.key == "fresh":
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(self.c_line)
                p.drawRoundedRect(QRectF(x, ym - 0.3 * U, W, 0.6 * U), 0.3 * U, 0.3 * U)
                p.setBrush(self.c_accent)
                p.drawRoundedRect(QRectF(x, ym - 0.3 * U, min(W, 18 * U), 0.6 * U), 0.3 * U, 0.3 * U)
                p.setBrush(Qt.BrushStyle.NoBrush)
            else:
                p.setPen(self._pen(self.c_accent, 0.5 if t.key == "classic" else 0.3))
                p.drawLine(QPointF(x, ym), QPointF(x + W, ym))
        return Row(h, draw, self.em * 0.1, False)

    # 小标题 ---------------------------------------------------------------
    def heading_row(self, text: str) -> Row:
        t, f, W = self.t, self.f, self.W
        align = Qt.AlignmentFlag.AlignHCenter if t.heading == "center" else Qt.AlignmentFlag.AlignLeft
        para = self.P(text, f.heading, W, align, 1.5)
        tw = para.line_width(0) if para.n else 0
        pad = 1.3 * U

        def draw(p: QPainter, x, y):
            ym = para.line_center(y)
            if t.heading == "center":
                p.setPen(self.c_accent)
                para.draw_line(p, 0, x, y)
                p.setPen(self._pen(self.c_line, 0.15))
                left_end = x + (W - tw) / 2 - 2 * U
                right_start = x + (W + tw) / 2 + 2 * U
                if left_end > x + W * 0.12 + 2 * U:
                    p.drawLine(QPointF(x + W * 0.12, ym), QPointF(left_end, ym))
                    p.drawLine(QPointF(right_start, ym), QPointF(x + W * 0.88, ym))
            elif t.heading == "tag":
                rh = para.px * 1.35
                rect = QRectF(x, ym - rh / 2, tw + pad * 2, rh)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(self.c_accent)
                p.drawRoundedRect(rect, rh / 2, rh / 2)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QColor("white"))
                para.draw_line(p, 0, x + pad, y)
                p.setPen(self._pen(self.c_line, 0.15))
                p.drawLine(QPointF(rect.right() + 1.5 * U, ym), QPointF(x + W, ym))
            elif t.heading == "plain":
                p.setPen(self.c_accent)
                para.draw_line(p, 0, x, y)
            else:
                p.setPen(self.c_accent)
                para.draw_line(p, 0, x, y)
                p.setPen(self._pen(self.c_line, 0.15))
                if tw + 2 * U < W:
                    p.drawLine(QPointF(x + tw + 1.8 * U, ym), QPointF(x + W, ym))
        return Row(para.pitch, draw, self.sp(self.em * 0.85), True)

    # 原料 -----------------------------------------------------------------
    def ingredient_rows(self) -> list[Row]:
        f, W, em = self.f, self.W, self.em
        items = parse_ingredients(self.r.ingredients)
        if not items:
            return []
        fm = QFontMetricsF(f.body)
        col_gap = 5 * U
        leaders = self.t.leaders
        gapx = 1.6 * U if leaders else em * 1.0
        plain = [i for i in items if not i.is_group]
        max_name = max((fm.horizontalAdvance(i.name) for i in plain), default=0.0)

        def tab_for(cw):  # 无引导线时，用量对齐到同一个“制表位”
            return min(max_name + gapx, cw * 0.62)

        def fits(i, cw):
            nw, aw = fm.horizontalAdvance(i.name), fm.horizontalAdvance(i.amount)
            if leaders:
                return nw + aw + 3 * U <= cw
            tab = tab_for(cw)
            return nw <= tab - gapx + 1 and aw <= cw - tab + 1
        cols = 1
        if len(plain) >= 4:
            for c in ((2,) if leaders else (3, 2)):
                if c == 3 and (W < 110 * U or len(plain) < 6):
                    continue
                if W < 68 * U:
                    continue
                cw = (W - col_gap * (c - 1)) / c
                if sum(1 for i in plain if fits(i, cw)) >= 0.85 * len(plain):
                    cols = c
                    break
        colw = (W - col_gap * (cols - 1)) / cols
        tab = tab_for(colw)

        def cell(it):
            if not it.amount:
                name = self.P(it.name, f.body, colw, Qt.AlignmentFlag.AlignLeft, 1.42)
                return name, None, 0.0, 0.0, name.height
            if leaders:
                amt_nat = fm.horizontalAdvance(it.amount)
                name_nat = fm.horizontalAdvance(it.name)
                # 名称短时，用量可以多占一些宽度，尽量不换行
                room = colw - min(name_nat, colw * 0.55) - gapx
                amt_box = min(amt_nat + 0.2 * U, max(colw * 0.45, room))
                name = self.P(it.name, f.body, colw - amt_box - gapx, Qt.AlignmentFlag.AlignLeft, 1.42)
                amt = self.P(it.amount, f.body, amt_box, Qt.AlignmentFlag.AlignRight, 1.42)
                ax = colw - amt_box
            else:
                # 名称宽度留一点余量，避免浮点误差导致最后一个字被挤到下一行
                name = self.P(it.name, f.body, tab - gapx + em * 0.4, Qt.AlignmentFlag.AlignLeft, 1.42)
                amt = self.P(it.amount, f.body, colw - tab, Qt.AlignmentFlag.AlignLeft, 1.42)
                amt_box = colw - tab
                ax = tab
            return name, amt, amt_box, ax, max(name.height, amt.height)

        def draw_cell(p: QPainter, x, y, c):
            name, amt, amt_box, ax_off, _ = c
            p.setPen(self.c_text)
            for i in range(name.n):
                name.draw_line(p, i, x, y + i * name.pitch)
            if amt:
                ax = x + ax_off
                for i in range(amt.n):
                    amt.draw_line(p, i, ax, y + i * amt.pitch)
                # 点状引导线
                if leaders and name.n >= 1 and amt.n >= 1:
                    li = name.n - 1
                    x0 = x + name.line_width(li) + 1.2 * U
                    x1 = ax + (amt_box - amt.line_width(0)) - 1.2 * U
                    yb = y + li * name.pitch + name.pitch * 0.62
                    if li > 0 or amt.n > 1:
                        x1 = x0 - 1  # 多行时不画
                    if x1 - x0 > 2 * U:
                        p.setPen(Qt.PenStyle.NoPen)
                        p.setBrush(self.c_line.darker(115))
                        r = 0.14 * U
                        step = 1.0 * U
                        n = int((x1 - x0) / step)
                        start = x1 - n * step
                        for k in range(n + 1):
                            p.drawEllipse(QPointF(start + k * step, yb), r, r)
                        p.setBrush(Qt.BrushStyle.NoBrush)

        rows: list[Row] = []
        buf = []

        def flush():
            nonlocal buf
            if not buf:
                return
            for k in range(0, len(buf), cols):
                group = [cell(it) for it in buf[k:k + cols]]
                h = max(c[4] for c in group)

                def draw(p, x, y, group=group):
                    for j, c in enumerate(group):
                        draw_cell(p, x + j * (colw + col_gap), y, c)
                rows.append(Row(h, draw, self.sp(em * 0.05), False))
            buf = []

        for it in items:
            if it.is_group:
                flush()
                gp = self.P(it.name, f.body_b, W, Qt.AlignmentFlag.AlignLeft, 1.42)
                for gr in self._para_rows(gp, self.c_accent, first_space=self.sp(em * 0.35), keep="all"):
                    gr.keep_next = True
                    rows.append(gr)
            else:
                buf.append(it)
        flush()
        return rows

    # 列表项（预处理 / 步骤 / 小贴士）---------------------------------------
    def _bullet_marker(self, para: Para):
        t, em = self.t, self.em

        def m(p: QPainter, x, top):
            cy = para.text_mid(top)
            cx = x + em * 0.38
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self.c_accent)
            if t.bullet == "diamond":
                d = em * 0.2
                path = QPainterPath()
                path.moveTo(cx, cy - d)
                path.lineTo(cx + d, cy)
                path.lineTo(cx, cy + d)
                path.lineTo(cx - d, cy)
                path.closeSubpath()
                p.drawPath(path)
            elif t.bullet == "dash":
                p.drawRect(QRectF(cx - em * 0.22, cy - em * 0.04, em * 0.44, em * 0.08))
            else:
                p.drawEllipse(QPointF(cx, cy), em * 0.15, em * 0.15)
            p.setBrush(Qt.BrushStyle.NoBrush)
        return m

    def _number_marker(self, n: int, para: Para, indent):
        t, f, em = self.t, self.f, self.em
        num = self.P(f"{n}.", f.num_plain, indent - em * 0.35, Qt.AlignmentFlag.AlignRight, 1.45)

        def m(p: QPainter, x, top):
            cy = para.text_mid(top)
            if t.numbers in ("filled", "outline"):
                d = em * 1.2
                rect = QRectF(x, cy - d / 2, d, d)
                if t.numbers == "filled":
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(self.c_accent)
                    p.drawEllipse(rect)
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QColor("white"))
                else:
                    p.setPen(self._pen(self.c_accent, 0.18))
                    p.drawEllipse(rect.adjusted(0.09 * U, 0.09 * U, -0.09 * U, -0.09 * U))
                    p.setPen(self.c_accent)
                p.setFont(f.num)
                p.drawText(rect, Qt.AlignmentFlag.AlignCenter, str(n))
            else:
                p.setPen(self.c_accent)
                num.draw_line(p, 0, x, top)
        return m

    def list_rows(self, lines: list[str], kind: str) -> list[Row]:
        f, W, em = self.f, self.W, self.em
        rows: list[Row] = []
        if kind == "steps":
            nw = QFontMetricsF(f.num_plain).horizontalAdvance(f"{len(lines)}.")
            indent = max(em * 1.7, nw + em * 0.75)
            gap = em * 0.32
        elif kind == "prep":
            indent = em * 1.05
            gap = em * 0.16
        else:  # tips
            indent = em * 1.05
            gap = em * 0.2
        color = self.c_muted if kind == "tips" else self.c_text
        for k, text in enumerate(lines):
            para = self.P(text, f.body, W - indent, Qt.AlignmentFlag.AlignLeft, 1.45)
            marker = (self._number_marker(k + 1, para, indent) if kind == "steps"
                      else self._bullet_marker(para))
            rows += self._para_rows(para, color, x_off=indent,
                                    first_space=self.sp(gap if k else em * 0.1), marker=marker)
        return rows

    # 全部 -----------------------------------------------------------------
    def build(self) -> list[Row]:
        r = self.r
        rows = self.header_rows()
        ing = self.ingredient_rows()
        prep = parse_lines(r.prep)
        steps = parse_lines(r.steps)
        tips = parse_lines(r.tips, strip_numbers=False)
        if ing:
            rows.append(self.heading_row("原料"))
            rows += ing
        if prep:
            rows.append(self.heading_row("预处理"))
            rows += self.list_rows(prep, "prep")
        if steps:
            if self.s.is_duplex and self.s.steps_on_back and (ing or prep):
                rows.append(Row(0, None, 0, False, brk=True))
            rows.append(self.heading_row("制作流程"))
            rows += self.list_rows(steps, "steps")
        if tips:
            rows.append(self.heading_row("小贴士"))
            rows += self.list_rows(tips, "tips")
        return rows

    def cont_row(self) -> Row:
        f, W = self.f, self.W
        if self.grid:  # 索引卡：红线上方一行写“菜名（续）”
            para = self.P(f"{self.r.display_title}（续）", f.small, W)

            def draw_g(p: QPainter, x, y):
                p.setPen(self.c_muted)
                para.draw_line(p, 0, x, y)
            return Row(para.pitch, draw_g, 0, False, anchor=para.pitch)
        if self.t.key == "elegant":  # 居中一行浅色小字，不画线，免得和小标题的细线叠在一起
            para = Para(f"{self.r.display_title}（续）", f.kicker, W, Qt.AlignmentFlag.AlignHCenter, 1.35)

            def draw_c(p: QPainter, x, y):
                p.setPen(self.c_muted)
                para.draw_line(p, 0, x, y)
            return Row(para.pitch + 0.8 * U, draw_c, 0, False)
        para = Para(f"{self.r.display_title}（续）", f.kicker, W, Qt.AlignmentFlag.AlignLeft, 1.35)
        h = para.pitch + 1.2 * U
        tw = para.line_width(0) if para.n else 0

        def draw(p: QPainter, x, y):
            p.setPen(self.c_accent)
            para.draw_line(p, 0, x, y)
            p.setPen(self._pen(self.c_line, 0.15))
            ym = para.line_center(y)
            if tw + 3 * U < W:
                p.drawLine(QPointF(x + tw + 1.8 * U, ym), QPointF(x + W, ym))
        return Row(h, draw, 0, False)


# ------------------------------------------------------------ 排版结果 ----
@dataclass
class RecipeLayout:
    recipe: Recipe
    theme: Theme
    builder: RecipeBuilder
    faces: list[list[tuple[Row, float]]]
    pt: float
    card_w: float     # mm
    card_h: float     # mm
    padding: float    # mm
    footer: bool
    footer_text: str
    content_h: float = 0.0   # 内容区高度（单位 U）

    @property
    def n_faces(self) -> int:
        return len(self.faces)

    def n_cards(self, duplex: bool) -> int:
        return math.ceil(self.n_faces / 2) if duplex else self.n_faces

    def paint_face(self, p: QPainter, i: int, background: bool = False):
        """在卡片坐标系 (0,0)-(card_w*U, card_h*U) 中绘制第 i 面。"""
        t = self.theme
        W, H, pad = self.card_w * U, self.card_h * U, self.padding * U
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        if background:
            p.fillRect(QRectF(0, 0, W, H), QColor("white"))
        p.setClipRect(QRectF(0, 0, W, H))
        # 边框
        if t.border == "double":
            a = pad * 0.42
            pen = QPen(QColor(t.accent))
            pen.setWidthF(0.3 * U)
            p.setPen(pen)
            p.drawRect(QRectF(a, a, W - 2 * a, H - 2 * a))
            pen.setWidthF(0.1 * U)
            p.setPen(pen)
            b = a + 0.75 * U
            p.drawRect(QRectF(b, b, W - 2 * b, H - 2 * b))
        elif t.border == "rounded":
            a = pad * 0.45
            pen = QPen(QColor(t.line))
            pen.setWidthF(0.25 * U)
            p.setPen(pen)
            p.drawRoundedRect(QRectF(a, a, W - 2 * a, H - 2 * a), 2.2 * U, 2.2 * U)
        # 索引卡横线：红线 + 下方等距浅蓝线（横贯整张卡）
        if t.grid:
            G = self.builder.G
            anchor = None
            for row, y in self.faces[i]:
                if row.anchor is not None:
                    anchor = y + row.anchor
                    break
            start = anchor if anchor is not None else 0.0
            bottom = self.content_h + 0.5
            pen = QPen(QColor(t.line))
            pen.setWidthF(0.12 * U)
            p.setPen(pen)
            k = 1
            while start + k * G <= bottom:
                yy = pad + start + k * G
                p.drawLine(QPointF(0, yy), QPointF(W, yy))
                k += 1
            if anchor is not None:
                pen = QPen(QColor(t.red or t.accent))
                pen.setWidthF(0.22 * U)
                p.setPen(pen)
                p.drawLine(QPointF(0, pad + anchor), QPointF(W, pad + anchor))
        # 内容
        for row, y in self.faces[i]:
            if row.draw:
                row.draw(p, pad, pad + y)
        # 页脚
        if self.footer:
            f = self.builder.f.small
            p.setFont(f)
            fh = f.pixelSize() * 1.4
            rect = QRectF(pad, H - pad - fh, W - 2 * pad, fh)
            p.setPen(QColor(t.muted))
            right = f"{i + 1}/{self.n_faces}" if self.n_faces > 1 else ""
            fm = QFontMetricsF(f)
            rw = fm.horizontalAdvance(right) + (2 * U if right else 0)
            if self.footer_text:
                txt = fm.elidedText(self.footer_text, Qt.TextElideMode.ElideRight, rect.width() - rw)
                p.drawText(rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, txt)
            if right:
                p.drawText(rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, right)
        p.restore()


def _layout_at(recipe: Recipe, s: Settings, theme: Theme, pt: float) -> RecipeLayout:
    W = (s.card_w - 2 * s.padding) * U
    H = (s.card_h - 2 * s.padding) * U
    b = RecipeBuilder(recipe, s, theme, pt, W)
    rows = b.build()
    footer_text = recipe.source.strip() if s.show_footer else ""
    fh = b.f.small.pixelSize() * 1.4 + 1.0 * U
    reserve = s.show_footer and bool(footer_text)
    faces = flow(rows, H - (fh if reserve else 0), b.cont_row)
    if len(faces) > 1 and not reserve:  # 多张卡需要页码
        reserve = True
        faces = flow(rows, H - fh, b.cont_row)
    return RecipeLayout(recipe, theme, b, faces, pt, s.card_w, s.card_h, s.padding,
                        reserve, footer_text, H - (fh if reserve else 0))


def layout_recipe(recipe: Recipe, s: Settings) -> RecipeLayout:
    """自动选择字号：尽量放进一张卡；放不下时用最少的卡并尽量用大字。"""
    theme = THEMES.get(s.theme, THEMES["classic"])
    duplex = s.is_duplex

    def cards(l: RecipeLayout) -> int:
        return l.n_cards(duplex)

    hi = _layout_at(recipe, s, theme, s.max_pt)
    if cards(hi) <= 1 or s.max_pt - s.min_pt < 0.05:
        return hi
    lo = _layout_at(recipe, s, theme, s.min_pt)
    goal = max(1, cards(lo))
    if cards(hi) <= goal:
        return hi
    best = lo
    a, b = s.min_pt, s.max_pt
    for _ in range(9):
        mid = round((a + b) / 2, 2)
        l = _layout_at(recipe, s, theme, mid)
        if cards(l) <= goal:
            best, a = l, mid
        else:
            b = mid
        if b - a < 0.08:
            break
    return best


class LayoutCache:
    def __init__(self, size: int = 300):
        self.size = size
        self._d: OrderedDict[tuple, RecipeLayout] = OrderedDict()

    def get(self, recipe: Recipe, s: Settings) -> RecipeLayout:
        key = (recipe.content_key(), s.layout_key())
        hit = self._d.get(key)
        if hit is not None:
            self._d.move_to_end(key)
            return hit
        l = layout_recipe(recipe, s)
        self._d[key] = l
        if len(self._d) > self.size:
            self._d.popitem(last=False)
        return l

    def clear(self):
        self._d.clear()
