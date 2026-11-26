"""视频导入界面。模型和 OCR 只在外部独立 Python 环境中运行。"""

import codecs
import os
import sys
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, QSettings, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QToolButton,
    QVBoxLayout,
)


def find_tool():
    configured = QSettings("RecipeCards", "RecipeCards").value("videoToolRoot", "")
    bases = [Path(p) for p in (os.environ.get("RECIPECARDS_VIDEO_HOME"), configured) if p]
    if getattr(sys, "frozen", False):
        directory = Path(sys.executable).resolve().parent
        bases.extend([directory, directory.parent, directory.parent.parent])
    else:
        bases.append(Path(__file__).resolve().parents[1])
    for root in bases:
        if (root / "tools/video2recipe/__main__.py").is_file() and (
            root / "tools/video2recipe/.venv/Scripts/python.exe"
        ).is_file():
            return root
    return None


class VideoImportDialog(QDialog):
    library_changed = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("从视频导入")
        self.resize(650, 480)
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.read_log)
        self.process.finished.connect(self.on_process_finished)
        self.process.errorOccurred.connect(self.failed)
        self.decoder = None
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("本地视频或 B 站链接，每行一项"))
        self.inputs = QPlainTextEdit()
        self.inputs.setPlaceholderText("粘贴视频链接，或选择本地视频")
        layout.addWidget(self.inputs)
        row = QHBoxLayout()
        self.browse = QPushButton("选择本地视频…")
        self.browse.clicked.connect(self.pick_files)
        row.addWidget(self.browse)
        self.parts = QCheckBox("导入全部分集")
        self.frames = QCheckBox("附关键帧拼图")
        self.manage = QCheckBox("自动启停本机千问")
        self.manage.setChecked(True)
        for box in (self.parts, self.frames, self.manage):
            row.addWidget(box)
        layout.addLayout(row)
        self.status = QLabel("准备导入")
        layout.addWidget(self.status)
        self.log = QPlainTextEdit(readOnly=True)
        self.log.document().setMaximumBlockCount(800)
        layout.addWidget(self.log)
        row = QHBoxLayout()
        self.locate = QPushButton("选择视频工具…")
        self.locate.clicked.connect(self.choose_tool)
        row.addWidget(self.locate)
        self.reports = QToolButton()
        self.reports.setText("查看核对报告")
        self.reports.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.report_menu = QMenu(self)
        self.reports.setMenu(self.report_menu)
        self.reports.setEnabled(False)
        row.addWidget(self.reports)
        row.addStretch()
        self.start_button = QPushButton("开始导入")
        self.start_button.clicked.connect(self.start)
        row.addWidget(self.start_button)
        close = QPushButton("关闭")
        close.clicked.connect(self.hide)
        row.addWidget(close)
        layout.addLayout(row)

    def running(self):
        return self.process.state() != QProcess.ProcessState.NotRunning

    def pick_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择做菜视频", "", "视频 (*.mp4 *.mkv *.mov *.webm *.avi *.m4v *.ts);;所有文件 (*)"
        )
        if files:
            self.inputs.appendPlainText("\n".join(files))

    def choose_tool(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择安装好的 tools/video2recipe.cmd", "", "视频导入工具 (video2recipe.cmd)"
        )
        if path:
            QSettings("RecipeCards", "RecipeCards").setValue(
                "videoToolRoot", str(Path(path).resolve().parents[1])
            )
            self.status.setText(
                "已找到视频工具" if find_tool() else "请先运行视频工具的安装脚本 setup-video.cmd"
            )

    def set_busy(self, value):
        for control in (
            self.start_button,
            self.inputs,
            self.browse,
            self.locate,
            self.parts,
            self.frames,
            self.manage,
        ):
            control.setEnabled(not value)

    def start(self):
        items = [s.strip().strip('"') for s in self.inputs.toPlainText().splitlines() if s.strip()]
        if not items:
            self.status.setText("请先选择视频或粘贴链接")
            return
        root = find_tool()
        if root is None:
            self.status.setText("请先安装独立视频工具，再用「选择视频工具」定位 video2recipe.cmd")
            return
        if not self.parent().flush_saves():
            return
        args = [
            "-X",
            "utf8",
            "-u",
            "-m",
            "tools.video2recipe",
            "run",
            "--library-dir",
            str(self.parent().store.data_dir),
        ]
        for box, flag in [
            (self.parts, "--all-parts"),
            (self.frames, "--frames"),
            (self.manage, "--manage-qwen"),
        ]:
            if box.isChecked():
                args.append(flag)
        env = QProcessEnvironment.systemEnvironment()
        env.remove("PYTHONHOME")
        env.insert("PYTHONPATH", str(root))
        env.insert("PYTHONUTF8", "1")
        self.process.setProcessEnvironment(env)
        self.process.setWorkingDirectory(str(root))
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.log.clear()
        self.report_menu.clear()
        self.reports.setEnabled(False)
        self.partial_line = ""
        self.set_busy(True)
        self.status.setText("正在导入，关闭此窗口后可继续编辑菜谱")
        self.process.start(str(root / "tools/video2recipe/.venv/Scripts/python.exe"), [*args, "--", *items])

    def read_log(self):
        data = bytes(self.process.readAllStandardOutput())
        if data and self.decoder:
            self.log.moveCursor(self.log.textCursor().MoveOperation.End)
            chunk = self.decoder.decode(data)
            self.log.insertPlainText(chunk)
            self.log.ensureCursorVisible()
            lines = (self.partial_line + chunk).split("\n")
            self.partial_line = lines.pop()
            for line in lines:
                prefix = "核对报告 "
                if line.startswith(prefix):
                    self.add_report(Path(line[len(prefix) :].strip()))

    def add_report(self, path):
        if path.name != "report.md" or not path.is_file():
            return
        with path.open(encoding="utf-8") as report:
            title = report.readline().strip().lstrip("# ").removesuffix(" · 菜谱核对报告")
        action = self.report_menu.addAction(title or path.parent.name)
        action.triggered.connect(
            lambda checked=False: QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        )
        self.reports.setEnabled(True)

    def on_process_finished(self, code, status):
        self.read_log()
        self.set_busy(False)
        ok = code == 0 and status == QProcess.ExitStatus.NormalExit
        self.status.setText(
            "导入完成，菜谱库已刷新" if ok else "有项目未完成，已入库的菜谱可在左侧查看；详情见上方记录"
        )
        self.library_changed.emit()

    def failed(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.set_busy(False)
            self.status.setText("无法启动视频工具：" + self.process.errorString())
