@echo off
cd /d "%~dp0"
if exist "C:\Python\Python310\python.exe" (
  "C:\Python\Python310\python.exe" "%~dp0scan.py"
) else (
  py -3 "%~dp0scan.py"
)
if errorlevel 1 pause
