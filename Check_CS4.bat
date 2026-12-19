@echo off
setlocal
cd /d "%~dp0"
call tools\prepare_venv.bat
if errorlevel 1 goto failed
".qt-preview-venv\Scripts\python.exe" -m pip install -r requirements-dev.txt
if errorlevel 1 goto failed
".qt-preview-venv\Scripts\python.exe" -m pytest -q
if errorlevel 1 goto failed
".qt-preview-venv\Scripts\python.exe" qt_window.py --self-test --self-test-report checks\windows-source-selftest.json
if errorlevel 1 goto failed
echo Checks passed.
pause
exit /b 0
:failed
echo Check failed. Please send this log.
pause
exit /b 1
