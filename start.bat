@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo 找不到 .venv 中的 Python，请在项目目录执行以下命令后重新启动。
    echo python -m venv .venv
    echo .venv\Scripts\python.exe -m pip install -r requirements.txt
    pause
    exit /b 1
)
if "%~1"=="" if exist ".venv\Scripts\pythonw.exe" if exist "scripts\start_desktop.py" (
    start "" ".venv\Scripts\pythonw.exe" "scripts\start_desktop.py"
    if not errorlevel 1 exit /b 0
)
".venv\Scripts\python.exe" "run.py" %*
set "result=%errorlevel%"
if not "%result%"=="0" pause
exit /b %result%
