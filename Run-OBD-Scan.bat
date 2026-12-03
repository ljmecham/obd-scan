@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"

set "PYTHON="
if exist "%~dp0python-path.txt" set /p PYTHON=<"%~dp0python-path.txt"
if not defined PYTHON (
  for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do set "PYTHON=%%P"
)
if not defined PYTHON set "PYTHON=python"

set "PYTHONW=!PYTHON!"
if /i "!PYTHON:~-10!"=="python.exe" set "PYTHONW=!PYTHON:python.exe=pythonw.exe!"

set "ONLINE="
curl.exe --connect-timeout 2 --max-time 2 -fsS -o NUL https://github.com >nul 2>&1
if not errorlevel 1 set "ONLINE=1"

set "DIRTY="
for /f "delims=" %%L in ('git status --porcelain 2^>nul') do set "DIRTY=1"

if not defined ONLINE goto launch
if defined DIRTY goto launch

for /f %%R in ('git rev-parse HEAD 2^>nul') do set "OLD=%%R"
git pull --ff-only >nul 2>&1
for /f %%R in ('git rev-parse HEAD 2^>nul') do set "NEW=%%R"
if /i "!OLD!"=="!NEW!" goto launch
git diff --name-only !OLD! !NEW! | findstr /i /c:"requirements.txt" /c:"Pipfile.lock" /c:"poetry.lock" >nul
if errorlevel 1 goto launch
"!PYTHON!" -m pip install --user --disable-pip-version-check -r "%~dp0requirements.txt" >nul 2>&1

:launch
if exist "!PYTHONW!" (
  start "" "!PYTHONW!" "%~dp0scan.py"
) else (
  start "" "!PYTHON!" "%~dp0scan.py"
)
exit /b 0
