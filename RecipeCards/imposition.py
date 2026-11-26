"""A4 拼版：把卡片排到纸上、裁切线、双面镜像、导出 PDF / 打印 / 测试页。"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from PySide6.QtCore import QMarginsF, QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QImage, QPageLayout, QPageSize,
                           QPainter, QPdfWriter, QPen)

from .cardlayout import SANS, U, LayoutCache, RecipeLayout, make_font, resolve_family
from .model import Recipe, Settings

PAGE_W, PAGE_H = 210.0, 297.0


# ------------------------------------------------------------------ 网格 ----
@dataclass
class Grid:
    cols: int
    rows: int
    slot_w: float     # 卡片在纸面上占的宽（旋转后）
    slot_h: float
    rotated: bool
    x0: float
    y0: float
    gap: float

    @property
    def per_page(self) -> int:
        return self.cols * self.rows

    def slot_rect(self, i: int) -> QRectF:
        r, c = divmod(i, self.cols)
        return QRectF(self.x0 + c * (self.slot_w + self.gap),
                      self.y0 + r * (self.slot_h + self.gap),
                      self.slot_w, self.slot_h)

    @property
    def rect(self) -> QRectF:
        w = self.cols * self.slot_w + (self.cols - 1) * self.gap
        h = self.rows * self.slot_h + (self.rows - 1) * self.gap
        return QRectF(self.x0, self.y0, w, h)


def _fit(w, h, s: Settings):
    aw = PAGE_W - 2 * s.margin
    ah = PAGE_H - 2 * s.margin
    cols = int((aw + s.gap + 1e-6) // (w + s.gap)) if w <= aw + 1e-6 else 0
    rows = int((ah + s.gap + 1e-6) // (h + s.gap)) if h <= ah + 1e-6 else 0
    return cols, rows


def compute_grid(s: Settings) -> Grid | None:
    cw, ch = s.card_w, s.card_h
    c1, r1 = _fit(cw, ch, s)
    best = (c1 * r1, False, c1, r1, cw, ch)
    if s.allow_rotate and abs(cw - ch) > 0.01:
        c2, r2 = _fit(ch, cw, s)
        if c2 * r2 > best[0]:
            best = (c2 * r2, True, c2, r2, ch, cw)
    n, rot, cols, rows, sw, sh = best
    if n == 0:
        return None
    gw = cols * sw + (cols - 1) * s.gap
    gh = rows * sh + (rows - 1) * s.gap
    return Grid(cols, rows, sw, sh, rot, (PAGE_W - gw) / 2, (PAGE_H - gh) / 2, s.gap)


def grid_summary(s: Settings) -> str:
    g = compute_grid(s)
    if not g:
        return "卡片太大，A4 纸放不下（请减小卡片尺寸或页边距）"
    used = g.per_page * s.card_w * s.card_h / (PAGE_W * PAGE_H) * 100
    rot = "，卡片横放" if g.rotated else ""
    return f"每张 A4 可放 {g.per_page} 张（{g.cols} 列 × {g.rows} 行{rot}），纸张利用率 {used:.0f}%"


# ------------------------------------------------------------------ 纸面 ----
@dataclass
class Placement:
    rect: QRectF            # 纸面上的位置（mm）
    angle: float            # 卡片内容旋转角度
    layout: RecipeLayout | None
    face: int


@dataclass
class Sheet:
    side: str               # front / back
    grid: Grid
    settings: Settings
    placements: list[Placement] = field(default_factory=list)
    number: int = 1         # 第几张纸


@dataclass
class Card:
    layout: RecipeLayout
    front: int
    back: int | None


def build_cards(recipes: list[Recipe], s: Settings, cache: LayoutCache) -> list[Card]:
    cards = []
    for r in recipes:
        l = cache.get(r, s)
        n = l.n_faces
        if s.is_duplex:
            for k in range(0, n, 2):
                cards.append(Card(l, k, k + 1 if k + 1 < n else None))
        else:
            for k in range(n):
                cards.append(Card(l, k, None))
    return cards


def _back_rect(r: QRectF, s: Settings) -> QRectF:
    if s.duplex == "long":
        return QRectF(PAGE_W - r.x() - r.width(), r.y(), r.width(), r.height())
    return QRectF(r.x(), PAGE_H - r.y() - r.height(), r.width(), r.height())


def _back_angle(a: float, s: Settings) -> float:
    # 长边翻转 = 左右镜像 → 角度取反；短边翻转 = 上下镜像 → 180° - 角度
    return (-a) % 360 if s.duplex == "long" else (180 - a) % 360


def build_sheets(cards: list[Card], s: Settings, start_slot: int = 0) -> list[Sheet]:
    g = compute_grid(s)
    if not g:
        return []
    per = g.per_page
    start_slot = max(0, min(start_slot, per - 1))
    total_slots = start_slot + len(cards)
    n_sheets = max(1, math.ceil(total_slots / per))
    angle = 90.0 if g.rotated else 0.0
    out = []
    for k in range(n_sheets):
        front = Sheet("front", g, s, number=k + 1)
        back = Sheet("back", g, s, number=k + 1) if s.is_duplex else None
        for slot in range(per):
            idx = k * per + slot - start_slot
            if idx < 0 or idx >= len(cards):
                continue
            c = cards[idx]
            rect = g.slot_rect(slot)
            front.placements.append(Placement(rect, angle, c.layout, c.front))
            if back is not None and c.back is not None:
                back.placements.append(Placement(_back_rect(rect, s), _back_angle(angle, s),
                                                 c.layout, c.back))
        out.append(front)
        if back is not None:
            out.append(back)
    return out


# ------------------------------------------------------------------ 绘制 ----
def _pen(color, width_mm, dash=None) -> QPen:
    pen = QPen(QColor(color))
    pen.setWidthF(width_mm * U)
    pen.setCapStyle(Qt.PenCapStyle.FlatCap)
    if dash:
        pen.setDashPattern(dash)
    return pen


def cut_positions(g: Grid):
    xs, ys = set(), set()
    for i in range(g.per_page):
        r = g.slot_rect(i)
        xs.update((round(r.left(), 3), round(r.right(), 3)))
        ys.update((round(r.top(), 3), round(r.bottom(), 3)))
    return sorted(xs), sorted(ys)


def paint_cut_marks(p: QPainter, g: Grid, mode: str):
    if mode == "none":
        return
    xs, ys = cut_positions(g)
    gr = g.rect
    p.save()
    if mode in ("both", "lines"):
        # 浅灰虚线：0.1 mm 粗，1.5 mm 实 / 1.5 mm 空
        p.setPen(_pen("#BDBDBD", 0.1, [15, 15]))
        ext = 3.0
        for x in xs:
            p.drawLine(QPointF(x * U, (gr.top() - ext) * U), QPointF(x * U, (gr.bottom() + ext) * U))
        for y in ys:
            p.drawLine(QPointF((gr.left() - ext) * U, y * U), QPointF((gr.right() + ext) * U, y * U))
    if mode in ("both", "corners"):
        p.setPen(_pen("#000000", 0.15))
        off, L = 1.0, 4.0
        for x in xs:
            top_room = gr.top() - off
            bot_room = PAGE_H - gr.bottom() - off
            if top_room > 0.5:
                p.drawLine(QPointF(x * U, (gr.top() - off - min(L, top_room)) * U),
                           QPointF(x * U, (gr.top() - off) * U))
            if bot_room > 0.5:
                p.drawLine(QPointF(x * U, (gr.bottom() + off) * U),
                           QPointF(x * U, (gr.bottom() + off + min(L, bot_room)) * U))
        for y in ys:
            l_room = gr.left() - off
            r_room = PAGE_W - gr.right() - off
            if l_room > 0.5:
                p.drawLine(QPointF((gr.left() - off - min(L, l_room)) * U, y * U),
                           QPointF((gr.left() - off) * U, y * U))
            if r_room > 0.5:
                p.drawLine(QPointF((gr.right() + off) * U, y * U),
                           QPointF((gr.right() + off + min(L, r_room)) * U, y * U))
    p.restore()


def paint_card(p: QPainter, rect_mm: QRectF, angle: float, layout: RecipeLayout, face: int,
               background: bool = False):
    p.save()
    c = rect_mm.center()
    p.translate(c.x() * U, c.y() * U)
    p.rotate(angle)
    p.translate(-layout.card_w * U / 2, -layout.card_h * U / 2)
    layout.paint_face(p, face, background)
    p.restore()


def paint_sheet(p: QPainter, sheet: Sheet, preview: bool = False):
    """在“纸面坐标系”（单位 0.01 mm，原点为纸张左上角）里画一整页。"""
    s = sheet.settings
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    if sheet.side == "back":
        p.translate(s.back_offset_x * U, s.back_offset_y * U)
    if preview:  # 预览时把空格位也画出来
        p.setPen(_pen("#E3E3E3", 0.2, [6, 6]))
        for i in range(sheet.grid.per_page):
            r = sheet.grid.slot_rect(i)
            if sheet.side == "back":
                r = _back_rect(r, s)
            p.drawRect(QRectF(r.x() * U, r.y() * U, r.width() * U, r.height() * U))
    for pl in sheet.placements:
        paint_card(p, pl.rect, pl.angle, pl.layout, pl.face)
    if sheet.side == "front":  # 裁切线画在最上层（只在正面）
        paint_cut_marks(p, sheet.grid, s.cut_marks)
    p.restore()


# ------------------------------------------------------------------ 输出 ----
def _a4_layout() -> QPageLayout:
    return QPageLayout(QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Portrait,
                       QMarginsF(0, 0, 0, 0), QPageLayout.Unit.Millimeter)


def export_pdf(path: str, n_pages: int, paint_fn, title: str = "菜谱卡片"):
    """paint_fn(painter, page_index)：在纸面坐标系（0.01 mm）中绘制一页。"""
    w = QPdfWriter(path)
    w.setPageLayout(_a4_layout())
    w.setResolution(1200)
    w.setTitle(title)
    w.setCreator("菜谱卡片 RecipeCards")
    p = QPainter(w)
    sc = w.resolution() / 25.4 / U
    for i in range(n_pages):
        if i:
            w.newPage()
        p.save()
        p.scale(sc, sc)
        paint_fn(p, i)
        p.restore()
    p.end()


def print_pages(printer, pages: list[int], paint_fn) -> bool:
    """printer 需已设置 A4、fullPage=True（原点 = 纸张左上角）。pages 为要打印的页序号。"""
    p = QPainter()
    if not p.begin(printer):
        return False
    sc = printer.resolution() / 25.4 / U
    for k, i in enumerate(pages):
        if k:
            printer.newPage()
        p.save()
        p.scale(sc, sc)
        paint_fn(p, i)
        p.restore()
    p.end()
    return True


def sheet_painter(sheets: list[Sheet]):
    return len(sheets), (lambda p, i: paint_sheet(p, sheets[i]))


def test_painter(s: Settings):
    return test_page_count(s), (lambda p, i: paint_test_page(p, s, i))


def render_sheet_image(sheet: Sheet, px_per_mm: float = 6.0, preview: bool = False) -> QImage:
    img = QImage(int(PAGE_W * px_per_mm), int(PAGE_H * px_per_mm), QImage.Format.Format_ARGB32)
    img.fill(QColor("white"))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    p.scale(px_per_mm / U, px_per_mm / U)
    paint_sheet(p, sheet, preview)
    p.end()
    return img


# ---------------------------------------------------------------- 测试页 ----
def _label(p: QPainter, x, y, text, pt=9.0, align=Qt.AlignmentFlag.AlignLeft, w=170.0, color="#222",
           bold=False):
    f = make_font(resolve_family(SANS), pt, bold)
    p.setFont(f)
    p.setPen(QColor(color))
    h = pt * 25.4 / 72 * 1.6
    rect = QRectF(x * U, y * U, w * U, h * 6 * U)
    if align == Qt.AlignmentFlag.AlignHCenter:
        rect.moveLeft((x - w / 2) * U)
    p.drawText(rect, int(align | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap), text)


def _ruler(p: QPainter, x, y, length, vertical=False):
    p.setPen(_pen("#000", 0.15))
    for mm in range(int(length) + 1):
        t = 4.0 if mm % 10 == 0 else (2.5 if mm % 5 == 0 else 1.5)
        if vertical:
            p.drawLine(QPointF(x * U, (y + mm) * U), QPointF((x + t) * U, (y + mm) * U))
        else:
            p.drawLine(QPointF((x + mm) * U, y * U), QPointF((x + mm) * U, (y - t) * U))
    if vertical:
        p.drawLine(QPointF(x * U, y * U), QPointF(x * U, (y + length) * U))
    else:
        p.drawLine(QPointF(x * U, y * U), QPointF((x + length) * U, y * U))
    f = make_font(resolve_family(SANS), 6)
    p.setFont(f)
    for mm in range(0, int(length) + 1, 10):
        if vertical:
            p.drawText(QRectF((x + 4.5) * U, (y + mm - 1.5) * U, 8 * U, 3 * U),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), str(mm))
        else:
            p.drawText(QRectF((x + mm - 4) * U, (y - 8) * U, 8 * U, 3 * U),
                       int(Qt.AlignmentFlag.AlignCenter), str(mm))


def _cross(p: QPainter, x, y):
    p.setPen(_pen("#000", 0.35))
    p.drawLine(QPointF((x - 13) * U, y * U), QPointF((x + 13) * U, y * U))
    p.drawLine(QPointF(x * U, (y - 13) * U), QPointF(x * U, (y + 13) * U))
    p.setPen(_pen("#000", 0.2))
    p.drawEllipse(QPointF(x * U, y * U), 3 * U, 3 * U)


def _scale(p: QPainter, x, y):
    """背面的读数刻度（1 mm 一格），中心对准正面十字应在的位置。"""
    p.setPen(_pen("#C62828", 0.15))
    f = make_font(resolve_family(SANS), 4.6)
    p.setFont(f)
    for v in range(-7, 8):
        t = 4.0 if v == 0 else (3.0 if v % 5 == 0 else 2.0)
        p.drawLine(QPointF((x + v) * U, (y + 8) * U), QPointF((x + v) * U, (y + 8 + t) * U))
        p.drawLine(QPointF((x + 8) * U, (y + v) * U), QPointF((x + 8 + t) * U, (y + v) * U))
    for v in (-6, -4, -2, 0, 2, 4, 6):
        txt = f"{v:+d}" if v else "0"
        p.drawText(QRectF((x + v - 1.5) * U, (y + 12.3) * U, 3 * U, 2 * U),
                   int(Qt.AlignmentFlag.AlignCenter), txt)
        p.drawText(QRectF((x + 12.5) * U, (y + v - 1) * U, 4 * U, 2 * U),
                   int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), txt)
    p.drawLine(QPointF((x - 7) * U, (y + 8) * U), QPointF((x + 7) * U, (y + 8) * U))
    p.drawLine(QPointF((x + 8) * U, (y - 7) * U), QPointF((x + 8) * U, (y + 7) * U))
    f2 = make_font(resolve_family(SANS), 5)
    p.setFont(f2)
    p.drawText(QRectF((x - 7) * U, (y + 14.5) * U, 14 * U, 2.5 * U), int(Qt.AlignmentFlag.AlignCenter), "X")
    p.drawText(QRectF((x + 16.5) * U, (y - 1.25) * U, 3 * U, 2.5 * U), int(Qt.AlignmentFlag.AlignLeft), "Y")
    p.setPen(_pen("#C62828", 0.12, [10, 10]))
    p.drawLine(QPointF((x - 6) * U, y * U), QPointF((x + 6) * U, y * U))
    p.drawLine(QPointF(x * U, (y - 6) * U), QPointF(x * U, (y + 6) * U))


TEST_POINTS = [(45.0, 215.0), (165.0, 215.0), (45.0, 262.0), (165.0, 262.0)]


def test_page_count(s: Settings) -> int:
    return 2 if s.is_duplex else 1


def paint_test_page(p: QPainter, s: Settings, index: int):
    g = compute_grid(s)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    if index == 0:
        if g:
            paint_cut_marks(p, g, s.cut_marks)
            p.setPen(_pen("#90A4AE", 0.2, [8, 8]))
            for i in range(g.per_page):
                r = g.slot_rect(i)
                p.drawRect(QRectF(r.x() * U, r.y() * U, r.width() * U, r.height() * U))
        _label(p, 105, 20, "打印校准页（正面）", 14, Qt.AlignmentFlag.AlignHCenter, bold=True)
        _ruler(p, 55, 55, 100)
        _ruler(p, 30, 62, 100, vertical=True)
        _label(p, 50, 72, "① 用尺子量上面的横线和左边的竖线，都应正好是 100 mm。\n"
                          "    如果不是：打印时选择“实际大小 / 100%”，关闭“适合页面 / 缩放以适合”。\n\n"
                          "② 虚线框是当前设置下卡片的位置，角线是裁切参考线。\n"
                          "    看看页边的角线有没有被打印机切掉；被切掉就把“页边距”调大一点。", 9, w=135)
        if s.is_duplex:
            _label(p, 50, 120, "③ 双面校准：这张纸会在背面打印红色刻度。\n"
                               "    打完后翻到背面，对着灯光看：正面的黑色十字\n"
                               "    落在背面红色刻度的哪个读数上，就把这个读数\n"
                               "    加到“背面偏移 X / Y”上（下面横刻度是 X，右边竖刻度是 Y）。\n"
                               "    厚卡纸透光差，可以先用普通 A4 纸打一张来校准。", 9, w=135)
            for (x, y) in TEST_POINTS:
                _cross(p, x, y)
        mode = {"single": "单面", "long": "双面·长边翻转", "short": "双面·短边翻转"}[s.duplex]
        _label(p, 105, 285, f"当前设置：卡片 {s.card_w:g}×{s.card_h:g} mm · 页边距 {s.margin:g} mm · "
                            f"{mode} · 背面偏移 X {s.back_offset_x:+g} / Y {s.back_offset_y:+g} mm",
               7.5, Qt.AlignmentFlag.AlignHCenter, color="#666")
    else:
        p.translate(s.back_offset_x * U, s.back_offset_y * U)
        _label(p, 105, 20, "打印校准页（背面）", 14, Qt.AlignmentFlag.AlignHCenter, bold=True)
        _label(p, 105, 32, "对着灯光看：正面的黑十字落在红色刻度的哪个读数上，就把读数加到“背面偏移”上。\n"
                           "例如十字在横刻度 +2 处 → 背面偏移 X 加 2；在竖刻度 -1 处 → 背面偏移 Y 减 1。",
               8.5, Qt.AlignmentFlag.AlignHCenter, w=180)
        for (x, y) in TEST_POINTS:
            r = QRectF(x - 0.0001, y - 0.0001, 0.0002, 0.0002)
            br = _back_rect(r, s).center()
            _scale(p, br.x(), br.y())
    p.restore()
