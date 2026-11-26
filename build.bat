@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem 打包成 exe：dist\RecipeCards\RecipeCards.exe
set "PY=python"
where py >nul 2>nul && set "PY=py -3"

if not exist ".venv\Scripts\python.exe" (
  %PY% -m venv .venv || goto :err
)
set "VPY=.venv\Scripts\python.exe"
"%VPY%" -m pip install --upgrade pip
"%VPY%" -m pip install -r requirements.txt pyinstaller || goto :err
"%VPY%" -m PyInstaller --noconfirm --clean RecipeCards.spec || goto :err

echo.
echo ==============================================
echo  打包完成：dist\RecipeCards\RecipeCards.exe
echo  把整个 dist\RecipeCards 文件夹复制到任意位置即可使用。
echo ==============================================
explorer "dist\RecipeCards"
pause
exit /b 0

:err
echo.
echo 打包失败，请看上面的错误信息。
pause
exit /b 1
