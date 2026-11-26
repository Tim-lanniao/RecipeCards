@echo off
setlocal
cd /d "%~dp0"
if not exist "tools\video2recipe\requirements.txt" (
  echo Extract the full RecipeCards video tools package first.
  exit /b 1
)
if not exist "tools\video2recipe\.venv\Scripts\python.exe" (
  where py >nul 2>nul
  if errorlevel 1 (
    python -m venv "tools\video2recipe\.venv" || exit /b 1
  ) else (
    py -3 -m venv "tools\video2recipe\.venv" || exit /b 1
  )
)
"tools\video2recipe\.venv\Scripts\python.exe" -m pip install -r "tools\video2recipe\requirements.txt"
exit /b %errorlevel%
