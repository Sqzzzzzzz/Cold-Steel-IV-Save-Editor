@echo off
setlocal
cd /d "%~dp0"
call tools\prepare_venv.bat
if errorlevel 1 goto failed
".qt-preview-venv\Scripts\python.exe" -m pip install -r requirements-qt.txt
if errorlevel 1 goto failed
".qt-preview-venv\Scripts\python.exe" qt_window.py %*
if errorlevel 1 goto failed
exit /b 0
:failed
echo Qt Preview could not run. Please send the error log from this window.
pause
exit /b 1
