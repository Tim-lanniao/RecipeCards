@echo off
setlocal
set "V2R_PY=%~dp0video2recipe\.venv\Scripts\python.exe"
if not exist "%V2R_PY%" (
  echo Set up the video2recipe virtual environment first. See README.md.
  exit /b 2
)
set "PYTHONPATH=%~dp0..;%PYTHONPATH%"
"%V2R_PY%" -X utf8 -m tools.video2recipe %*
exit /b %errorlevel%
