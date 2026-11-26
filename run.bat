@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem 直接用源码运行（第一次会自动安装依赖）
set "PY=python"
where py >nul 2>nul && set "PY=py -3"

if not exist ".venv\Scripts\python.exe" (
  echo 正在创建虚拟环境并安装依赖，第一次需要一两分钟……
  %PY% -m venv .venv || goto :err
)
rem 安装中断后再次启动，也能补齐虚拟环境里缺少的依赖。
".venv\Scripts\python.exe" -m pip --disable-pip-version-check install -q -r requirements.txt || goto :err
start "" ".venv\Scripts\pythonw.exe" main.py || goto :err
exit /b 0

:err
echo.
echo 启动失败，请查看上方错误信息。首次运行需要 Python 3.10 或更高版本。
pause
exit /b 1
