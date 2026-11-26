"""主窗口：菜谱库 + 编辑 + 预览 + 导出/打印。"""
from __future__ import annotations

import copy
import datetime as _dt
import functools
import uuid

from PySide6.QtCore import QCollator, QLocale, QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import (QAction, QDesktopServices, QIcon, QKeySequence,
                           QPageLayout, QPageSize)
from PySide6.QtWidgets import (QCheckBox, QCompleter,
                               QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMainWindow,
                               QMenu, QMessageBox, QPlainTextEdit, QPushButton,
                               QScrollArea, QSpinBox, QSplitter, QTabWidget,
                               QToolButton, QVBoxLayout, QWidget)

from . import imposition as im
from .cardlayout import LayoutCache
from .model import APP_NAME, Recipe, Store, resource_path
from .preview import PagePreview, PreviewItem
from .settings_dialog import SettingsDialog
from .video_import import VideoImportDialog

HINT_ING = ("每行一种原料，名称和用量之间空一格，例如：\n"
            "五花肉 500g\n生姜 3片\n盐 适量\n\n"
            "用【】或以冒号结尾的一行作为分组：\n【调料】\n生抽 2勺")
HINT_PREP = "每行一项，例如：\n五花肉切3cm方块，冷水下锅焯水\n生姜切片，葱切段"
HINT_STEPS = "每行一个步骤，不用写序号（会自动编号）。\n一个步骤里可以写很长，会自动换行。"
HINT_TIPS = "可选。每行一条。"


def _label(text: str, hint: str = "") -> QLabel:
    l = QLabel(f"<b>{text}</b>" + (f"&nbsp;&nbsp;<span style='color:#888'>{hint}</span>" if hint else ""))
    return l


class MainWindow(QMainWindow):
    def __init__(self, store: Store):
        super().__init__()
        self.store = store
        self.s = store.settings
        self.cache = LayoutCache()
        self.recipes: dict[str, Recipe] = {r.id: r for r in store.load_all()}
        self.current_id: str | None = None
        self.dirty: set[str] = set()
        self.sheet_index = 0
        self._loading = False
        self._settings_dlg: SettingsDialog | None = None
        self._video_dlg = None
        self.collator = QCollator(QLocale(QLocale.Language.Chinese, QLocale.Country.China))

        self.setWindowTitle(APP_NAME)
        icon = resource_path("assets", "icon.png")
        if icon.exists():
            self.setWindowIcon(QIcon(str(icon)))

        self.save_timer = QTimer(self, singleShot=True, interval=700)
        self.save_timer.timeout.connect(self.flush_saves)
        self.preview_timer = QTimer(self, singleShot=True, interval=150)
        self.preview_timer.timeout.connect(self.refresh_previews)
        self.settings_timer = QTimer(self, singleShot=True, interval=600)
        self.settings_timer.timeout.connect(self.store.save_settings)

        self._build_ui()
        self._build_toolbar()
        self.reload_list()
        if self.list.count():
            self.list.setCurrentRow(0)
        else:
            self._set_editor_enabled(False)
        self.refresh_previews()

        qs = QSettings("RecipeCards", "RecipeCards")
        geo = qs.value("geometry")
        if geo:
            self.restoreGeometry(geo)
        else:
            self.resize(1360, 840)
        st = qs.value("splitter")
        if st:
            self.splitter.restoreState(st)

    # ================================================================ UI ====
    def _build_ui(self):
        # 左：菜谱库 -----------------------------------------------------
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(8, 8, 4, 8)
        self.search = QLineEdit(placeholderText="搜索菜名 / 分类 / 原料…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter_list)
        lv.addWidget(self.search)
        self.list = QListWidget()
        self.list.currentItemChanged.connect(self._on_select)
        self.list.itemChanged.connect(self._on_item_checked)
        lv.addWidget(self.list, 1)
        row = QHBoxLayout()
        for text, fn in (("新建", self.new_recipe), ("复制", self.duplicate_recipe), ("删除", self.delete_recipe)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        lv.addLayout(row)
        row = QHBoxLayout()
        self.print_count = QLabel()
        self.print_count.setStyleSheet("color:#555;")
        row.addWidget(self.print_count, 1)
        b_all = QPushButton("全选")
        b_none = QPushButton("清空")
        b_all.clicked.connect(lambda: self._check_all(True))
        b_none.clicked.connect(lambda: self._check_all(False))
        for b in (b_all, b_none):
            b.setMaximumWidth(56)
            row.addWidget(b)
        lv.addLayout(row)
        tip = QLabel("勾选的菜谱会排进 A4 打印。")
        tip.setStyleSheet("color:#888;")
        lv.addWidget(tip)

        # 中：编辑 -------------------------------------------------------
        form = QWidget()
        fv = QVBoxLayout(form)
        fv.setContentsMargins(8, 8, 8, 8)
        fv.setSpacing(4)
        self.e_title = QLineEdit(placeholderText="菜名")
        f = self.e_title.font()
        f.setPointSizeF(f.pointSizeF() * 1.5)
        f.setBold(True)
        self.e_title.setFont(f)
        fv.addWidget(self.e_title)
        labels = QHBoxLayout()
        for text, stretch in (("分类", 3), ("份量", 2), ("准备时间", 2), ("烹饪时间", 2)):
            lb = QLabel(text)
            lb.setStyleSheet("color:#777;")
            labels.addWidget(lb, stretch)
        fv.addSpacing(4)
        fv.addLayout(labels)
        row = QHBoxLayout()
        self.e_cat = QLineEdit(placeholderText="如：家常菜 · 猪肉")
        self.e_serv = QLineEdit(placeholderText="如：2人份")
        self.e_prep_t = QLineEdit(placeholderText="如：15分钟")
        self.e_cook_t = QLineEdit(placeholderText="如：30分钟")
        row.addWidget(self.e_cat, 3)
        row.addWidget(self.e_serv, 2)
        row.addWidget(self.e_prep_t, 2)
        row.addWidget(self.e_cook_t, 2)
        fv.addLayout(row)

        def text_edit(hint, min_h):
            e = QPlainTextEdit()
            e.setPlaceholderText(hint)
            e.setTabChangesFocus(True)
            e.setMinimumHeight(min_h)
            return e
        self.e_ing = text_edit(HINT_ING, 150)
        self.e_prep = text_edit(HINT_PREP, 90)
        self.e_steps = text_edit(HINT_STEPS, 170)
        self.e_tips = text_edit(HINT_TIPS, 60)
        fv.addSpacing(6)
        fv.addWidget(_label("原料", "名称 用量，每行一种"))
        fv.addWidget(self.e_ing, 3)
        fv.addWidget(_label("预处理", "每行一项"))
        fv.addWidget(self.e_prep, 2)
        fv.addWidget(_label("制作流程", "每行一步，自动编号"))
        fv.addWidget(self.e_steps, 4)
        fv.addWidget(_label("小贴士"))
        fv.addWidget(self.e_tips, 1)
        fv.addWidget(_label("来源 / 备注", "显示在卡片底部"))
        self.e_source = QLineEdit()
        fv.addWidget(self.e_source)
        self.editor = form
        scroll = QScrollArea()
        scroll.setWidget(form)
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(380)

        for w in (self.e_title, self.e_cat, self.e_serv, self.e_prep_t, self.e_cook_t, self.e_source):
            w.textChanged.connect(self._on_edit)
        for w in (self.e_ing, self.e_prep, self.e_steps, self.e_tips):
            w.textChanged.connect(self._on_edit)

        # 右：预览 -------------------------------------------------------
        self.tabs = QTabWidget()
        card_tab = QWidget()
        cv = QVBoxLayout(card_tab)
        cv.setContentsMargins(0, 6, 0, 0)
        self.card_info = QLabel()
        self.card_info.setContentsMargins(8, 0, 8, 0)
        cv.addWidget(self.card_info)
        self.card_preview = PagePreview(placeholder="在左侧选择或新建一个菜谱")
        cv.addWidget(self.card_preview, 1)
        self.tabs.addTab(card_tab, "卡片预览")

        sheet_tab = QWidget()
        sv = QVBoxLayout(sheet_tab)
        sv.setContentsMargins(0, 6, 0, 0)
        nav = QHBoxLayout()
        nav.setContentsMargins(8, 0, 8, 0)
        self.b_prev = QToolButton(text="◀")
        self.b_next = QToolButton(text="▶")
        self.b_prev.clicked.connect(lambda: self._step_sheet(-1))
        self.b_next.clicked.connect(lambda: self._step_sheet(1))
        self.sheet_label = QLabel()
        nav.addWidget(self.b_prev)
        nav.addWidget(self.sheet_label)
        nav.addWidget(self.b_next)
        nav.addSpacing(16)
        nav.addWidget(QLabel("从第"))
        self.start_slot = QSpinBox()
        self.start_slot.setRange(1, 1)
        self.start_slot.setToolTip("上次打印剩下半张纸？把它放回去，从空着的格子开始打。\n格子按从左到右、从上到下编号。")
        self.start_slot.valueChanged.connect(self._schedule_preview)
        nav.addWidget(self.start_slot)
        nav.addWidget(QLabel("格开始"))
        nav.addStretch()
        b_pdf = QPushButton("导出 PDF")
        b_print = QPushButton("打印…")
        b_pdf.clicked.connect(self.export_pdf)
        b_print.clicked.connect(self.print_cards)
        nav.addWidget(b_pdf)
        nav.addWidget(b_print)
        sv.addLayout(nav)
        self.sheet_info = QLabel()
        self.sheet_info.setContentsMargins(8, 2, 8, 0)
        self.sheet_info.setStyleSheet("color:#666;")
        sv.addWidget(self.sheet_info)
        self.sheet_preview = PagePreview(placeholder="在左侧勾选要打印的菜谱")
        sv.addWidget(self.sheet_preview, 1)
        self.tabs.addTab(sheet_tab, "A4 排版预览")
        self.tabs.currentChanged.connect(self._schedule_preview)

        self.splitter = QSplitter()
        self.splitter.addWidget(left)
        self.splitter.addWidget(scroll)
        self.splitter.addWidget(self.tabs)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setStretchFactor(2, 2)
        self.splitter.setSizes([230, 470, 620])
        self.setCentralWidget(self.splitter)
        self.statusBar()

    def _build_toolbar(self):
        tb = self.addToolBar("工具栏")
        tb.setObjectName("main_toolbar")
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)

        def act(text, fn, key=None, tip=None):
            a = QAction(text, self)
            a.triggered.connect(fn)
            if key:
                a.setShortcut(QKeySequence(key))
            if tip:
                a.setToolTip(tip)
            tb.addAction(a)
            return a
        act("新建", self.new_recipe, "Ctrl+N", "新建菜谱 (Ctrl+N)")
        act("复制", self.duplicate_recipe, "Ctrl+D", "复制当前菜谱 (Ctrl+D)")
        act("从视频导入…", self.open_video)
        act("重新读取菜谱库", self.reload_library, "F5")
        tb.addSeparator()
        act("排版设置", self.open_settings, "Ctrl+,", "卡片尺寸、双面、主题、字号 (Ctrl+,)")
        tb.addSeparator()
        act("导出 PDF", self.export_pdf, "Ctrl+E", "把勾选的菜谱排版导出为 PDF (Ctrl+E)")
        act("打印", self.print_cards, "Ctrl+P", "直接打印勾选的菜谱 (Ctrl+P)")
        cal = QToolButton()
        cal.setText("校准页")
        cal.setToolTip("检查打印比例和双面对齐")
        cal.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        m = QMenu(cal)
        m.addAction("打印校准页…", self.print_test_page)
        m.addAction("导出校准页 PDF", self.export_test_page)
        cal.setMenu(m)
        tb.addWidget(cal)
        tb.addSeparator()
        act("打开数据文件夹", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.store.data_dir))))
        act("使用说明", self.show_help)
        a = QAction(self)
        a.setShortcut(QKeySequence("Ctrl+F"))
        a.triggered.connect(lambda: (self.search.setFocus(), self.search.selectAll()))
        self.addAction(a)

    # ============================================================ 列表 ====
    def _sorted_recipes(self) -> list[Recipe]:
        rs = list(self.recipes.values())
        rs.sort(key=functools.cmp_to_key(
            lambda a, b: self.collator.compare(a.display_title, b.display_title)))
        return rs

    def _item_text(self, r: Recipe) -> str:
        return r.display_title + (f"   · {r.category.strip()}" if r.category.strip() else "")

    def reload_list(self, select_id: str | None = None):
        select_id = select_id or self.current_id
        self.list.blockSignals(True)
        self.list.clear()
        checked = set(self.s.print_ids)
        for r in self._sorted_recipes():
            it = QListWidgetItem(self._item_text(r))
            it.setData(Qt.ItemDataRole.UserRole, r.id)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if r.id in checked else Qt.CheckState.Unchecked)
            self.list.addItem(it)
        self.list.blockSignals(False)
        self._filter_list(self.search.text())
        if select_id:
            for i in range(self.list.count()):
                if self.list.item(i).data(Qt.ItemDataRole.UserRole) == select_id:
                    self.list.setCurrentRow(i)
                    break
        self._update_print_count()
        cats = sorted({r.category.strip() for r in self.recipes.values() if r.category.strip()})
        comp = QCompleter(cats, self)
        comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.e_cat.setCompleter(comp)

    def _filter_list(self, text: str):
        t = text.strip().lower()
        for i in range(self.list.count()):
            it = self.list.item(i)
            r = self.recipes.get(it.data(Qt.ItemDataRole.UserRole))
            hay = f"{r.title}\n{r.category}\n{r.ingredients}".lower() if r else ""
            it.setHidden(bool(t) and t not in hay)

    def _current_item(self) -> QListWidgetItem | None:
        return self.list.currentItem()

    def _on_select(self, cur: QListWidgetItem | None, _prev=None):
        self.flush_saves()
        if cur is None:
            self.current_id = None
            self._set_editor_enabled(False)
            self._schedule_preview()
            return
        self.current_id = cur.data(Qt.ItemDataRole.UserRole)
        self._load_editor(self.recipes[self.current_id])
        self._set_editor_enabled(True)
        self._schedule_preview()

    def _on_item_checked(self, it: QListWidgetItem):
        rid = it.data(Qt.ItemDataRole.UserRole)
        ids = [i for i in self.s.print_ids if i != rid]
        if it.checkState() == Qt.CheckState.Checked:
            ids.append(rid)
        self.s.print_ids = ids
        self.settings_timer.start()
        self._update_print_count()
        self._schedule_preview()

    def _check_all(self, on: bool):
        self.list.blockSignals(True)
        for i in range(self.list.count()):
            it = self.list.item(i)
            if not it.isHidden():
                it.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.list.blockSignals(False)
        self.s.print_ids = [self.list.item(i).data(Qt.ItemDataRole.UserRole)
                            for i in range(self.list.count())
                            if self.list.item(i).checkState() == Qt.CheckState.Checked]
        self.settings_timer.start()
        self._update_print_count()
        self._schedule_preview()

    def _update_print_count(self):
        n = len([i for i in self.s.print_ids if i in self.recipes])
        self.print_count.setText(f"已勾选 {n} 个")

    # ============================================================ 编辑 ====
    def _set_editor_enabled(self, on: bool):
        self.editor.setEnabled(on)
        if not on:
            self._load_editor(Recipe(id=""))

    def _load_editor(self, r: Recipe):
        self._loading = True
        self.e_title.setText(r.title)
        self.e_cat.setText(r.category)
        self.e_serv.setText(r.servings)
        self.e_prep_t.setText(r.prep_time)
        self.e_cook_t.setText(r.cook_time)
        self.e_ing.setPlainText(r.ingredients)
        self.e_prep.setPlainText(r.prep)
        self.e_steps.setPlainText(r.steps)
        self.e_tips.setPlainText(r.tips)
        self.e_source.setText(r.source)
        self._loading = False

    def _on_edit(self):
        if self._loading or not self.current_id:
            return
        r = self.recipes[self.current_id]
        r.title = self.e_title.text()
        r.category = self.e_cat.text()
        r.servings = self.e_serv.text()
        r.prep_time = self.e_prep_t.text()
        r.cook_time = self.e_cook_t.text()
        r.ingredients = self.e_ing.toPlainText()
        r.prep = self.e_prep.toPlainText()
        r.steps = self.e_steps.toPlainText()
        r.tips = self.e_tips.toPlainText()
        r.source = self.e_source.text()
        it = self._current_item()
        if it is not None:
            self.list.blockSignals(True)
            it.setText(self._item_text(r))
            self.list.blockSignals(False)
        self.dirty.add(r.id)
        self.save_timer.start()
        self._schedule_preview()

    def flush_saves(self):
        if not self.dirty:
            return True
        failed = []
        for rid in list(self.dirty):
            r = self.recipes.get(rid)
            if r is None:
                continue
            try:
                self.store.save(r)
                self.dirty.discard(rid)
            except Exception as e:
                failed.append(f"{r.display_title}: {e}")
        if failed:
            QMessageBox.warning(self, "保存失败", "\n".join(failed))
            return False
        self.statusBar().showMessage("已自动保存", 2000)
        return True

    def open_video(self):
        if self._video_dlg is None:
            self._video_dlg = VideoImportDialog(self)
            self._video_dlg.library_changed.connect(self.reload_library)
        self._video_dlg.show()
        self._video_dlg.raise_()

    def reload_library(self):
        if not self.flush_saves():
            return
        before = set(self.recipes)
        self.recipes = {r.id: r for r in self.store.load_all()}
        added = self.recipes.keys() - before
        selected = max(added, key=lambda rid: self.recipes[rid].updated) if added else self.current_id
        self.current_id = None
        self.cache.clear()
        self.reload_list(selected)
        if self.current_id is None:
            if self.list.count():
                self.list.setCurrentRow(0)
            else:
                self._set_editor_enabled(False)
        self._schedule_preview()
        self.statusBar().showMessage(f'已重新读取菜谱库，新增 {len(added)} 份',5000)

    def new_recipe(self):
        self.flush_saves()
        r = Recipe()
        self.recipes[r.id] = r
        self.store.save(r)
        self.reload_list(r.id)
        self.e_title.setFocus()

    def duplicate_recipe(self):
        if not self.current_id:
            return
        self.flush_saves()
        src = self.recipes[self.current_id]
        r = copy.deepcopy(src)
        r.id = uuid.uuid4().hex[:12]
        r.title = (src.title or "未命名菜谱") + "（副本）"
        self.recipes[r.id] = r
        self.store.save(r)
        self.reload_list(r.id)

    def delete_recipe(self):
        if not self.current_id:
            return
        r = self.recipes[self.current_id]
        ok = QMessageBox.question(
            self, "删除菜谱",
            f"确定删除“{r.display_title}”吗？\n\n文件会被移到数据文件夹里的“回收站”，需要时可以拿回来。")
        if ok != QMessageBox.StandardButton.Yes:
            return
        row = self.list.currentRow()
        self.dirty.discard(r.id)
        self.store.delete(r)
        del self.recipes[r.id]
        self.s.print_ids = [i for i in self.s.print_ids if i != r.id]
        self.settings_timer.start()
        self.current_id = None
        self.reload_list()
        if self.list.count():
            self.list.setCurrentRow(min(row, self.list.count() - 1))
        else:
            self._set_editor_enabled(False)
        self._schedule_preview()

    # ============================================================ 预览 ====
    def _schedule_preview(self, *_):
        self.preview_timer.start()

    def _print_recipes(self) -> list[Recipe]:
        ids = set(self.s.print_ids)
        return [r for r in self._sorted_recipes() if r.id in ids]

    def refresh_previews(self):
        s = self.s
        # 当前卡片
        r = self.recipes.get(self.current_id) if self.current_id else None
        if r is None:
            self.card_preview.set_items([])
            self.card_info.setText("")
        else:
            l = self.cache.get(r, s)
            items = []
            for i in range(l.n_faces):
                if s.is_duplex:
                    label = f"第 {i // 2 + 1} 张 · {'正面' if i % 2 == 0 else '背面'}"
                else:
                    label = f"第 {i + 1} 张" if l.n_faces > 1 else ""
                items.append(PreviewItem(s.card_w, s.card_h,
                                         (lambda p, i=i, l=l: l.paint_face(p, i)), label))
            self.card_preview.set_items(items)
            n_cards = l.n_cards(s.is_duplex)
            msg = f"卡片 {s.card_w:g}×{s.card_h:g} mm　·　自动字号 {l.pt:.1f} pt　·　共 {n_cards} 张卡片"
            if n_cards > 1:
                msg += "　<span style='color:#C62828'>（内容较多，已自动续卡；可在排版设置里调小最小字号或换大卡片）</span>"
            self.card_info.setText(msg)

        # A4 排版
        g = im.compute_grid(s)
        per = g.per_page if g else 1
        self.start_slot.blockSignals(True)
        self.start_slot.setRange(1, per)
        self.start_slot.blockSignals(False)
        rs = self._print_recipes()
        if not g:
            self.sheet_preview.placeholder = im.grid_summary(s)
            self.sheet_preview.set_items([])
            self.sheet_label.setText("")
            self.sheet_info.setText("")
            return
        if not rs:
            self.sheet_preview.placeholder = "在左侧勾选要打印的菜谱"
            self.sheet_preview.set_items([])
            self.sheet_label.setText("—")
            self.sheet_info.setText(im.grid_summary(s))
            return
        cards = im.build_cards(rs, s, self.cache)
        sheets = im.build_sheets(cards, s, self.start_slot.value() - 1)
        n_paper = max(sh.number for sh in sheets)
        self.sheet_index = max(0, min(self.sheet_index, n_paper - 1))
        cur = [sh for sh in sheets if sh.number == self.sheet_index + 1]
        items = []
        for sh in cur:
            label = "正面" if sh.side == "front" else (
                "背面（长边翻转后）" if s.duplex == "long" else "背面（短边翻转后）")
            items.append(PreviewItem(im.PAGE_W, im.PAGE_H,
                                     (lambda p, sh=sh: im.paint_sheet(p, sh, preview=True)),
                                     label if s.is_duplex else ""))
        self.sheet_preview.set_items(items)
        self.sheet_label.setText(f" 第 {self.sheet_index + 1} / {n_paper} 张纸 ")
        self.b_prev.setEnabled(self.sheet_index > 0)
        self.b_next.setEnabled(self.sheet_index < n_paper - 1)
        pages = len(sheets)
        self.sheet_info.setText(
            f"{len(rs)} 个菜谱 → {len(cards)} 张卡片 → {n_paper} 张 A4（PDF 共 {pages} 页）　·　"
            + im.grid_summary(s))

    def _step_sheet(self, d: int):
        self.sheet_index += d
        self.refresh_previews()

    # ======================================================== 导出/打印 ====
    def _sheets_for_output(self):
        self.flush_saves()
        rs = self._print_recipes()
        if not rs:
            r = self.recipes.get(self.current_id) if self.current_id else None
            if r is None:
                QMessageBox.information(self, APP_NAME, "请先在左侧勾选要打印的菜谱。")
                return None, []
            rs = [r]
            self.statusBar().showMessage(f"没有勾选菜谱，只输出当前的“{r.display_title}”", 5000)
        if not im.compute_grid(self.s):
            QMessageBox.warning(self, APP_NAME, im.grid_summary(self.s))
            return None, []
        cards = im.build_cards(rs, self.s, self.cache)
        return im.build_sheets(cards, self.s, self.start_slot.value() - 1), rs

    def _ask_pdf_path(self, default_name: str) -> str | None:
        self.store.export_dir.mkdir(parents=True, exist_ok=True)
        path, _ = QFileDialog.getSaveFileName(self, "导出 PDF", str(self.store.export_dir / default_name),
                                              "PDF 文件 (*.pdf)")
        if not path:
            return None
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        return path

    def export_pdf(self):
        sheets, rs = self._sheets_for_output()
        if not sheets:
            return
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M")
        name = f"{rs[0].display_title}.pdf" if len(rs) == 1 else f"菜谱卡片_{stamp}.pdf"
        path = self._ask_pdf_path(name)
        if not path:
            return
        try:
            n, fn = im.sheet_painter(sheets)
            im.export_pdf(path, n, fn, title="菜谱卡片")
        except Exception as e:
            QMessageBox.critical(self, "导出失败", str(e))
            return
        self.statusBar().showMessage(f"已导出：{path}", 8000)
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _make_printer(self, duplex_auto: bool):
        from PySide6.QtPrintSupport import QPrinter
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        printer.setPageOrientation(QPageLayout.Orientation.Portrait)
        printer.setFullPage(True)
        printer.setDocName("菜谱卡片")
        if duplex_auto and self.s.is_duplex:
            printer.setDuplex(QPrinter.DuplexMode.DuplexLongSide if self.s.duplex == "long"
                              else QPrinter.DuplexMode.DuplexShortSide)
        else:
            printer.setDuplex(QPrinter.DuplexMode.DuplexNone)
        return printer

    def _run_print(self, n_pages: int, paint_fn, title: str):
        from PySide6.QtPrintSupport import QAbstractPrintDialog, QPrintDialog, QPrinter
        manual = False
        if self.s.is_duplex:
            box = QMessageBox(self)
            box.setWindowTitle("双面打印")
            box.setText("用哪种方式双面打印？")
            box.setInformativeText(
                "厚卡纸一般走手动进纸，打印机不能自动双面，这时选“手动双面”：\n"
                "先打所有正面，翻面放回去后再打背面。")
            b_manual = box.addButton("手动双面", QMessageBox.ButtonRole.AcceptRole)
            b_auto = box.addButton("打印机自动双面", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() not in (b_manual, b_auto):
                return
            manual = box.clickedButton() is b_manual
        printer = self._make_printer(duplex_auto=not manual)
        dlg = QPrintDialog(printer, self)
        dlg.setWindowTitle(title)
        dlg.setOption(QAbstractPrintDialog.PrintDialogOption.PrintPageRange, not manual)
        dlg.setMinMax(1, n_pages)
        if dlg.exec() != QPrintDialog.DialogCode.Accepted:
            return
        # 再次确保 A4 / 原点在纸张左上角（有的驱动会在对话框里改掉）
        printer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        printer.setPageOrientation(QPageLayout.Orientation.Portrait)
        printer.setFullPage(True)
        pages = list(range(n_pages))
        if not manual and printer.printRange() == QPrinter.PrintRange.PageRange:
            a, b = printer.fromPage(), printer.toPage()
            if a and b:
                pages = list(range(a - 1, min(b, n_pages)))
        if not manual:
            ok = im.print_pages(printer, pages, paint_fn)
            self._print_done(ok)
            return
        fronts = pages[0::2]
        backs = pages[1::2]
        ok = im.print_pages(printer, fronts, paint_fn)
        if not ok:
            self._print_done(False)
            return
        box = QMessageBox(self)
        box.setWindowTitle("手动双面 · 第 2 步")
        flip = "长边（左右翻，像翻书）" if self.s.duplex == "long" else "短边（上下翻，像翻日历）"
        box.setText(f"正面共 {len(fronts)} 页已发送到打印机。")
        box.setInformativeText(
            f"等正面全部打完后：\n"
            f"1. 把打好的纸沿{flip}翻面；\n"
            f"2. 按打印机说明放回手动进纸口（通常要打印面朝向与第一次相反）；\n"
            f"3. 点“打印背面”。\n\n"
            f"第一次建议先用校准页试一下方向。")
        cb = QCheckBox("倒序打印背面（如果放回去的纸是最后一张在最上面）")
        box.setCheckBox(cb)
        b_go = box.addButton("打印背面", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not b_go:
            return
        if cb.isChecked():
            backs = list(reversed(backs))
        ok = im.print_pages(printer, backs, paint_fn)
        self._print_done(ok)

    def _print_done(self, ok: bool):
        if ok:
            self.statusBar().showMessage("已发送到打印机", 6000)
        else:
            QMessageBox.warning(self, "打印失败", "无法开始打印，请检查打印机。")

    def print_cards(self):
        sheets, _ = self._sheets_for_output()
        if not sheets:
            return
        n, fn = im.sheet_painter(sheets)
        self._run_print(n, fn, "打印菜谱卡片")

    def print_test_page(self):
        n, fn = im.test_painter(self.s)
        self._run_print(n, fn, "打印校准页")

    def export_test_page(self):
        path = self._ask_pdf_path("打印校准页.pdf")
        if not path:
            return
        n, fn = im.test_painter(self.s)
        im.export_pdf(path, n, fn, title="打印校准页")
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    # ============================================================ 设置 ====
    def open_settings(self):
        if self._settings_dlg is None:
            self._settings_dlg = SettingsDialog(self.s, str(self.store.data_dir), self)
            self._settings_dlg.changed.connect(self._on_settings_changed)
            self._settings_dlg.data_dir_changed.connect(self._on_data_dir_changed)
        self._settings_dlg.show()
        self._settings_dlg.raise_()
        self._settings_dlg.activateWindow()

    def _on_settings_changed(self):
        self.settings_timer.start()
        self._schedule_preview()

    def _on_data_dir_changed(self, d: str):
        self.flush_saves()
        self.s.data_dir = d
        self.store.save_settings()
        self.store = Store(self.s)
        self.store.install_samples_if_empty()
        self.recipes = {r.id: r for r in self.store.load_all()}
        self.current_id = None
        self.reload_list()
        if self.list.count():
            self.list.setCurrentRow(0)
        else:
            self._set_editor_enabled(False)
        self._schedule_preview()
        self.statusBar().showMessage(f"数据文件夹已改为：{d}", 6000)

    # ============================================================ 其他 ====
    def show_help(self):
        QMessageBox.information(self, "使用说明", (
            "1. 左侧新建菜谱，中间填写内容，右侧实时预览。所有修改自动保存。\n"
            "2. 原料每行一种：“五花肉 500g”；用【调料】或“腌料：”分组。\n"
            "3. 预处理、制作流程每行一项，序号自动生成，长句会自动换行。\n"
            "4. 在左侧勾选要打印的菜谱，切到“A4 排版预览”检查，然后导出 PDF 或直接打印。\n"
            "5. 打印时一定选“实际大小 / 100%”，不要选“适合页面”。\n"
            "6. 硬卡纸：在打印机属性里把纸张类型设为“厚纸/卡片纸”，用手动进纸口。\n"
            "7. 第一次使用先打“校准页”，确认比例和双面对齐。\n"
            "8. 剩半张纸：在“A4 排版预览”里设置“从第 N 格开始”。\n\n"
            f"菜谱保存在：{self.store.recipe_dir}"))

    def closeEvent(self, ev):
        if self._video_dlg and self._video_dlg.running():
            ev.ignore()
            self.statusBar().showMessage("视频仍在导入，任务结束后可以退出。",6000)
            return
        self.flush_saves()
        try:
            self.store.save_settings()
        except Exception:
            pass
        qs = QSettings("RecipeCards", "RecipeCards")
        qs.setValue("geometry", self.saveGeometry())
        qs.setValue("splitter", self.splitter.saveState())
        super().closeEvent(ev)
