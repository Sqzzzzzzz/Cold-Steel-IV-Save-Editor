@echo off
setlocal
cd /d "%~dp0"
call tools\prepare_venv.bat release
if errorlevel 1 goto failed
rem Keep unrelated Qt/ICU DLLs on the caller's PATH out of the executable.
set "PATH=%CD%\.qt-preview-venv\Scripts;%SystemRoot%\System32;%SystemRoot%"
".qt-preview-venv\Scripts\python.exe" -m pip install -r requirements-release.txt
if errorlevel 1 goto failed
".qt-preview-venv\Scripts\python.exe" tools\build_release.py
if errorlevel 1 goto failed
echo SUCCESS: dist\CS4_Inventory_Editor.exe
pause
exit /b 0
:failed
echo BUILD FAILED. Please send the full error log.
pause
exit /b 1
