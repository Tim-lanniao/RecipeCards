"""菜谱卡片 —— 录入菜谱，自动排版到 A4，打印后裁成卡片。"""
import sys
import traceback


def main():
    if sys.platform == "win32":
        try:  # 让任务栏显示本程序自己的图标
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("RecipeCards.App")
        except Exception:
            pass

    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox

    from RecipeCards.main_window import MainWindow
    from RecipeCards.model import APP_NAME, Store, resource_path

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("RecipeCards")
    icon = resource_path("assets", "icon.png")
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))

    def excepthook(t, v, tb):
        msg = "".join(traceback.format_exception(t, v, tb))
        print(msg, file=sys.stderr)
        try:
            QMessageBox.critical(None, "出错了", "程序遇到一个错误（数据已自动保存）：\n\n" + msg[-2500:])
        except Exception:
            pass
    sys.excepthook = excepthook

    store = Store()
    store.install_samples_if_empty()
    w = MainWindow(store)
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    try:
        main()
    except Exception:
        if sys.platform != "win32" or sys.stderr is not None:
            raise
        # pythonw 没有控制台，Qt 初始化前的错误也要能看到。
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, traceback.format_exc()[-2500:], "菜谱卡片启动失败", 0x10)
        sys.exit(1)
