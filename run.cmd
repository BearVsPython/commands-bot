@echo off
setlocal
cd /d "%~dp0"

if exist "venv\Scripts\python.exe" goto venv_ready

where py >nul 2>nul
if errorlevel 1 goto python_fallback
py -3 -m venv venv
if errorlevel 1 exit /b %errorlevel%
goto venv_ready

:python_fallback
python -m venv venv
if errorlevel 1 exit /b %errorlevel%

:venv_ready
"venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 exit /b %errorlevel%

"venv\Scripts\python.exe" -m commands_bot
exit /b %errorlevel%
