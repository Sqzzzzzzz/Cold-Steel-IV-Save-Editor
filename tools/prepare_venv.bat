@echo off
setlocal
rem Called from the project root. Prefer the existing environment, even
rem when a newer, unsupported Python is now the launcher's default.
set "venv=.qt-preview-venv"
set "versions=3.14 3.13 3.12 3.11 3.10"
set "check=import sys; sys.exit(not ((3,10) <= sys.version_info < (3,15) and sys.maxsize > 2**32))"
if /i "%~1"=="release" set "versions=3.14"
if /i "%~1"=="release" set "check=import sys; sys.exit(not (sys.version_info[:2] == (3,14) and sys.maxsize > 2**32))"
if exist "%venv%" goto verify

rem Only probe installed versions. Both the legacy launcher and the install
rem manager support -0, but use different spellings for the version tags.
set "PYLAUNCHER_ALLOW_INSTALL="
for %%V in (%versions%) do set "installed%%V="
for /f "tokens=1" %%T in ('py -0 2^>nul') do (
  for %%V in (%versions%) do (
    for %%S in (-V:%%V -V:%%V[-64] -V:%%V-64 -%%V -%%V-64) do if "%%T"=="%%S" set "installed%%V=1"
  )
)
for %%V in (%versions%) do if defined installed%%V (
  call py -%%V -I -c "%check%"
  if not errorlevel 1 (
    call py -%%V -I -m venv "%venv%"
    if errorlevel 1 exit /b 1
    goto verify
  )
)
if /i "%~1"=="release" goto release_error
echo Install 64-bit Python 3.10 through 3.14 with the Python launcher. Release builds use 3.14.
exit /b 1

:verify
if not exist "%venv%\Scripts\python.exe" goto invalid
"%venv%\Scripts\python.exe" -I -c "%check%"
if not errorlevel 1 exit /b 0
:invalid
if /i "%~1"=="release" goto release_error
echo Existing %venv% is unusable. Rename it and retry with 64-bit Python 3.10 through 3.14.
exit /b 1

:release_error
echo Release builds require 64-bit Python 3.14. Install it and rename any incompatible %venv% before retrying.
exit /b 1
