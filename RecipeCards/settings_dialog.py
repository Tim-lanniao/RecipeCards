"""排版设置对话框（非模态，改动实时生效）。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFileDialog, QFontComboBox,
                               QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout, QWidget)

from .cardlayout import THEMES, resolve_family
from .imposition import grid_summary
from .model import CARD_PRESETS, CUT_MARK_MODES, DUPLEX_MODES, Settings


def _spin(lo, hi, step=0.5, dec=1, suffix=" mm") -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setSingleStep(step)
    s.setDecimals(dec)
    s.setSuffix(suffix)
    s.setKeyboardTracking(False)
    return s


class SettingsDialog(QDialog):
    changed = Signal()
    data_dir_changed = Signal(str)

    def __init__(self, settings: Settings, data_dir: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("排版设置")
        self.setMinimumWidth(480)
        self.s = settings
        self._loading = False

        root = QVBoxLayout(self)

        # 卡片与纸张 ------------------------------------------------------
        g1 = QGroupBox("卡片与纸张（A4）")
        f1 = QFormLayout(g1)
        self.preset = QComboBox()
        for k, (name, _, _) in CARD_PRESETS.items():
            self.preset.addItem(name, k)
        f1.addRow("卡片尺寸", self.preset)
        row = QHBoxLayout()
        self.card_w = _spin(30, 280)
        self.card_h = _spin(30, 280)
        row.addWidget(QLabel("宽"))
        row.addWidget(self.card_w)
        row.addWidget(QLabel("高"))
        row.addWidget(self.card_h)
        row.addStretch()
        f1.addRow("", self._wrap(row))
        self.rotate = QCheckBox("允许把卡片横过来摆，以便多放几张")
        f1.addRow("", self.rotate)
        self.margin = _spin(0, 30)
        self.margin.setToolTip("纸张四周留白。大多数打印机四边有 3–5 mm 打不到。")
        f1.addRow("页边距", self.margin)
        self.gap = _spin(0, 20)
        self.gap.setToolTip("0 = 相邻卡片共用一条裁切线，裁切次数最少。")
        f1.addRow("卡片间距", self.gap)
        self.padding = _spin(2, 15)
        self.padding.setToolTip("文字离卡片边缘的距离，留足可以容忍裁切误差。")
        f1.addRow("卡片内边距", self.padding)
        self.cut = QComboBox()
        for k, v in CUT_MARK_MODES.items():
            self.cut.addItem(v, k)
        f1.addRow("裁切标记", self.cut)
        self.summary = QLabel()
        self.summary.setStyleSheet("color:#2E7D32;")
        self.summary.setWordWrap(True)
        f1.addRow("", self.summary)
        root.addWidget(g1)

        # 双面 ------------------------------------------------------------
        g2 = QGroupBox("单面 / 双面")
        f2 = QFormLayout(g2)
        self.duplex = QComboBox()
        for k, v in DUPLEX_MODES.items():
            self.duplex.addItem(v, k)
        f2.addRow("打印方式", self.duplex)
        self.steps_back = QCheckBox("正面放原料和预处理，背面放制作流程")
        f2.addRow("", self.steps_back)
        row = QHBoxLayout()
        self.off_x = _spin(-15, 15, 0.1, 1)
        self.off_y = _spin(-15, 15, 0.1, 1)
        row.addWidget(QLabel("X"))
        row.addWidget(self.off_x)
        row.addWidget(QLabel("Y"))
        row.addWidget(self.off_y)
        row.addStretch()
        f2.addRow("背面偏移", self._wrap(row))
        tip = QLabel("先打印“校准页”，按页面上的说明读出数值，加到背面偏移上。")
        tip.setStyleSheet("color:#777;")
        tip.setWordWrap(True)
        f2.addRow("", tip)
        root.addWidget(g2)

        # 样式 ------------------------------------------------------------
        g3 = QGroupBox("样式")
        f3 = QFormLayout(g3)
        self.theme = QComboBox()
        for k, t in THEMES.items():
            self.theme.addItem(t.name, k)
        f3.addRow("主题", self.theme)
        self.custom_fonts = QCheckBox("自定义字体（不勾选则跟随主题）")
        f3.addRow("", self.custom_fonts)
        self.title_font = QFontComboBox()
        self.body_font = QFontComboBox()
        for fc in (self.title_font, self.body_font):
            fc.setWritingSystem(QFontDatabase.WritingSystem.SimplifiedChinese)
        f3.addRow("标题字体", self.title_font)
        f3.addRow("正文字体", self.body_font)
        row = QHBoxLayout()
        self.max_pt = _spin(5, 16, 0.5, 1, " pt")
        self.min_pt = _spin(4, 14, 0.5, 1, " pt")
        row.addWidget(QLabel("最大"))
        row.addWidget(self.max_pt)
        row.addWidget(QLabel("最小"))
        row.addWidget(self.min_pt)
        row.addStretch()
        f3.addRow("正文字号", self._wrap(row))
        t2 = QLabel("内容多时自动从最大字号往下缩；缩到最小还放不下，就续到下一张卡。")
        t2.setStyleSheet("color:#777;")
        t2.setWordWrap(True)
        f3.addRow("", t2)
        self.footer = QCheckBox("在卡片底部显示“来源/备注”")
        f3.addRow("", self.footer)
        root.addWidget(g3)

        # 数据文件夹 ------------------------------------------------------
        g4 = QGroupBox("数据")
        f4 = QHBoxLayout(g4)
        self.dir_label = QLabel(data_dir)
        self.dir_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.dir_label.setWordWrap(True)
        b = QPushButton("更改…")
        b.clicked.connect(self._pick_dir)
        f4.addWidget(self.dir_label, 1)
        f4.addWidget(b)
        root.addWidget(g4)

        bb = QDialogButtonBox()
        reset = bb.addButton("恢复默认", QDialogButtonBox.ButtonRole.ResetRole)
        close = bb.addButton("关闭", QDialogButtonBox.ButtonRole.AcceptRole)
        reset.clicked.connect(self._reset)
        close.clicked.connect(self.accept)
        root.addWidget(bb)

        self._load()
        for w in (self.card_w, self.card_h, self.margin, self.gap, self.padding,
                  self.off_x, self.off_y, self.max_pt, self.min_pt):
            w.valueChanged.connect(self._apply)
        for w in (self.preset, self.cut, self.duplex, self.theme):
            w.currentIndexChanged.connect(self._apply)
        for w in (self.rotate, self.steps_back, self.custom_fonts, self.footer):
            w.toggled.connect(self._apply)
        for w in (self.title_font, self.body_font):
            w.currentFontChanged.connect(self._apply)

    @staticmethod
    def _wrap(layout) -> QWidget:
        w = QWidget()
        layout.setContentsMargins(0, 0, 0, 0)
        w.setLayout(layout)
        return w

    def _load(self):
        s = self.s
        self._loading = True
        self.preset.setCurrentIndex(max(0, self.preset.findData(s.card_preset)))
        self.card_w.setValue(s.card_w)
        self.card_h.setValue(s.card_h)
        self.rotate.setChecked(s.allow_rotate)
        self.margin.setValue(s.margin)
        self.gap.setValue(s.gap)
        self.padding.setValue(s.padding)
        self.cut.setCurrentIndex(max(0, self.cut.findData(s.cut_marks)))
        self.duplex.setCurrentIndex(max(0, self.duplex.findData(s.duplex)))
        self.steps_back.setChecked(s.steps_on_back)
        self.off_x.setValue(s.back_offset_x)
        self.off_y.setValue(s.back_offset_y)
        self.theme.setCurrentIndex(max(0, self.theme.findData(s.theme)))
        self.custom_fonts.setChecked(s.custom_fonts)
        t = THEMES.get(s.theme, THEMES["classic"])
        self.title_font.setCurrentFont(QFont(s.title_font or resolve_family(t.title_fonts)))
        self.body_font.setCurrentFont(QFont(s.body_font or resolve_family(t.body_fonts)))
        self.max_pt.setValue(s.max_pt)
        self.min_pt.setValue(s.min_pt)
        self.footer.setChecked(s.show_footer)
        self._loading = False
        self._update_enabled()

    def _update_enabled(self):
        custom = self.preset.currentData() == "custom"
        self.card_w.setEnabled(custom)
        self.card_h.setEnabled(custom)
        dup = self.duplex.currentData() != "single"
        for w in (self.steps_back, self.off_x, self.off_y):
            w.setEnabled(dup)
        cf = self.custom_fonts.isChecked()
        self.title_font.setEnabled(cf)
        self.body_font.setEnabled(cf)
        self.summary.setText(grid_summary(self.s))

    def _apply(self):
        if self._loading:
            return
        s = self.s
        prev_preset = s.card_preset
        s.card_preset = self.preset.currentData()
        if s.card_preset == "custom":
            s.card_w = self.card_w.value()
            s.card_h = self.card_h.value()
        s.allow_rotate = self.rotate.isChecked()
        s.margin = self.margin.value()
        s.gap = self.gap.value()
        s.padding = self.padding.value()
        s.cut_marks = self.cut.currentData()
        s.duplex = self.duplex.currentData()
        s.steps_on_back = self.steps_back.isChecked()
        s.back_offset_x = self.off_x.value()
        s.back_offset_y = self.off_y.value()
        prev_theme = s.theme
        s.theme = self.theme.currentData()
        s.custom_fonts = self.custom_fonts.isChecked()
        if s.custom_fonts:
            s.title_font = self.title_font.currentFont().family()
            s.body_font = self.body_font.currentFont().family()
        s.max_pt = self.max_pt.value()
        s.min_pt = min(self.min_pt.value(), s.max_pt)
        s.show_footer = self.footer.isChecked()
        s.normalize()
        # 切换预设或主题后，把联动的控件刷新一下
        if prev_preset != s.card_preset or (prev_theme != s.theme and not s.custom_fonts):
            self._load()
        self._update_enabled()
        self.changed.emit()

    def _reset(self):
        keep = (self.s.data_dir, list(self.s.print_ids))
        fresh = Settings()
        for k, v in fresh.to_dict().items():
            setattr(self.s, k, v)
        self.s.data_dir, self.s.print_ids = keep
        self._load()
        self.changed.emit()

    def _pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择菜谱数据文件夹", self.dir_label.text())
        if d:
            self.dir_label.setText(d)
            self.data_dir_changed.emit(d)

