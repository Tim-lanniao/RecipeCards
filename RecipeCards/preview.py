"""预览控件：直接用矢量方式按比例绘制纸面/卡片，缩放不会模糊。"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from .cardlayout import U


@dataclass
class PreviewItem:
    w_mm: float
    h_mm: float
    paint: Callable[[QPainter], None]   # 在 0.01 mm 坐标系中绘制
    label: str = ""


class PagePreview(QWidget):
    PAD = 18
    GAP = 18
    LABEL_H = 22

    def __init__(self, parent=None, placeholder: str = ""):
        super().__init__(parent)
        self.items: list[PreviewItem] = []
        self.placeholder = placeholder
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(240, 240)

    def set_items(self, items: list[PreviewItem]):
        self.items = items
        self.update()

    def _arrange(self):
        """选择列数，使每个条目尽可能大。返回 (cols, scale px/mm)。"""
        n = len(self.items)
        W = self.width() - 2 * self.PAD
        H = self.height() - 2 * self.PAD
        mw = max(i.w_mm for i in self.items)
        mh = max(i.h_mm for i in self.items)
        best = (1, 0.0)
        for cols in range(1, n + 1):
            rows = math.ceil(n / cols)
            sw = (W - (cols - 1) * self.GAP) / (cols * mw)
            sh = (H - (rows - 1) * self.GAP - rows * self.LABEL_H) / (rows * mh)
            s = min(sw, sh)
            if s > best[1]:
                best = (cols, s)
        return best

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.fillRect(self.rect(), QColor("#E7E7E9"))
        if not self.items:
            p.setPen(QColor("#888"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                       self.placeholder)
            return
        cols, s = self._arrange()
        if s <= 0:
            return
        n = len(self.items)
        rows = math.ceil(n / cols)
        mw = max(i.w_mm for i in self.items)
        mh = max(i.h_mm for i in self.items)
        cell_w, cell_h = mw * s, mh * s + self.LABEL_H
        total_w = cols * cell_w + (cols - 1) * self.GAP
        total_h = rows * cell_h + (rows - 1) * self.GAP
        x0 = (self.width() - total_w) / 2
        y0 = (self.height() - total_h) / 2
        for k, it in enumerate(self.items):
            r, c = divmod(k, cols)
            w, h = it.w_mm * s, it.h_mm * s
            cx = x0 + c * (cell_w + self.GAP) + (cell_w - w) / 2
            cy = y0 + r * (cell_h + self.GAP) + (mh * s - h) / 2
            rect = QRectF(cx, cy, w, h)
            # 阴影 + 白纸
            p.setPen(Qt.PenStyle.NoPen)
            for d, a in ((4, 18), (2, 30)):
                p.setBrush(QColor(0, 0, 0, a))
                p.drawRect(rect.translated(d / 2, d))
            p.setBrush(QColor("white"))
            p.drawRect(rect)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.save()
            p.setClipRect(rect)
            p.translate(cx, cy)
            p.scale(s / U, s / U)
            try:
                it.paint(p)
            finally:
                p.restore()
            p.setPen(QPen(QColor("#BDBDBD"), 1))
            p.drawRect(rect)
            if it.label:
                p.setPen(QColor("#555"))
                lr = QRectF(x0 + c * (cell_w + self.GAP), y0 + r * (cell_h + self.GAP) + mh * s + 4,
                            cell_w, self.LABEL_H - 4)
                p.drawText(lr, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, it.label)
        p.end()
