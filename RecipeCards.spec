# -*- mode: python ; coding: utf-8 -*-
# 默认打包为文件夹，发布单文件时使用 pyinstaller RecipeCards.spec -- --onefile。
import argparse
import sys

parser = argparse.ArgumentParser()
parser.add_argument("--onefile", action="store_true", help="将程序和依赖打包为单个可执行文件")
onefile = parser.parse_args().onefile

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
    datas=[("assets", "assets"), ("samples", "samples")],
    hiddenimports=["PySide6.QtPrintSupport"],
    excludes=["tkinter", "unittest", "pydoc", "PySide6.QtQml", "PySide6.QtQuick",
              "PySide6.QtNetwork", "PySide6.QtSql", "PySide6.QtTest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries if onefile else [],
    a.datas if onefile else [],
    exclude_binaries=not onefile,
    name="RecipeCards",
    console=False,
    icon="assets/icon.ico" if sys.platform == "win32" else None,
    upx=False,
)
if not onefile:
    coll = COLLECT(exe, a.binaries, a.datas, name="RecipeCards", upx=False)
