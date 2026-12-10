@echo off
chcp 65001 >nul
setlocal
set "REPO_DIR=%~dp0"
set "PORTABLE_PY=%REPO_DIR%..\.tools\py311\python.exe"
if exist "%PORTABLE_PY%" (
  "%PORTABLE_PY%" "%REPO_DIR%scripts\start_local_viewer.py"
) else (
  python "%REPO_DIR%scripts\start_local_viewer.py"
)
pause
