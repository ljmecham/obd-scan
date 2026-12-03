@echo off
setlocal EnableExtensions EnableDelayedExpansion
echo OBD Scan setup
echo.

where git >nul 2>&1
if not errorlevel 1 goto git_ready

echo Git is not installed. Trying to install it...
where winget >nul 2>&1
if errorlevel 1 goto no_winget_git
winget install --id Git.Git -e --source winget --accept-package-agreements --accept-source-agreements
if errorlevel 1 goto git_install_failed
set "PATH=%ProgramFiles%\Git\cmd;%LocalAppData%\Programs\Git\cmd;%PATH%"
where git >nul 2>&1
if errorlevel 1 goto git_install_failed
goto git_ready

:no_winget_git
echo.
echo This PC cannot install Git automatically.
echo Download Git from https://git-scm.com/download/win
echo Install it, then double-click this installer again.
echo.
pause
exit /b 1

:git_install_failed
echo.
echo Git did not finish installing.
echo Download it from https://git-scm.com/download/win
echo Install it, then double-click this installer again.
echo.
pause
exit /b 1

:git_ready
set "DEST=%USERPROFILE%\OBD-Scan"
if exist "%DEST%\.git" goto update_copy
if exist "%DEST%" goto dest_in_the_way

echo Downloading OBD Scan...
git clone https://github.com/ljmecham/obd-scan.git "%DEST%"
if errorlevel 1 goto clone_failed
goto install_python

:update_copy
echo Updating the copy already on this PC...
git -C "%DEST%" pull --ff-only origin main >nul 2>&1
if not errorlevel 1 goto install_python
if not exist "%DEST%\scan.py" goto pull_failed
if not exist "%DEST%\Run-OBD-Scan.bat" goto pull_failed
echo Could not download an update from GitHub. Using the copy already on this PC.
goto install_python

:dest_in_the_way
echo.
echo %DEST% is already there, but it is not a copy of the OBD Scan project.
echo Move or rename that folder, then double-click this installer again.
echo.
pause
exit /b 1

:clone_failed
echo.
echo The download did not finish. Check the internet connection and run this again.
echo.
pause
exit /b 1

:pull_failed
echo.
echo The existing copy could not be updated. If you changed files in
echo %DEST%
echo ask for help before running this installer again. Your saved drives were not deleted.
echo.
pause
exit /b 1

:install_python
call :FindPython
if defined PYTHON goto install_deps

echo Python was not found. Trying to install it for this Windows user...
where winget >nul 2>&1
if errorlevel 1 goto no_winget_python
winget install --id Python.Python.3.12 -e --source winget --scope user --accept-package-agreements --accept-source-agreements
set "PATH=%LocalAppData%\Programs\Python\Python312;%LocalAppData%\Programs\Python\Python312\Scripts;%LocalAppData%\Programs\Python\Python311;%LocalAppData%\Programs\Python\Python311\Scripts;%PATH%"
call :FindPython
if defined PYTHON goto install_deps

echo.
echo Python was installed, but this window cannot see it yet.
echo Close this window, double-click the installer once more, and it should finish.
echo.
pause
exit /b 1

:no_winget_python
echo.
echo Download Python from https://www.python.org/downloads/windows/
echo During setup, turn on "Add python.exe to PATH".
echo Then double-click this installer again.
echo.
pause
exit /b 1

:install_deps
echo Installing the pieces the app needs...
"%PYTHON%" -m pip install --user --disable-pip-version-check -r "%DEST%\requirements.txt"
if errorlevel 1 goto pip_failed
>"%DEST%\python-path.txt" echo(%PYTHON%

echo Creating the Desktop shortcut...
powershell -NoProfile -Command "& { $dest = Join-Path $env:USERPROFILE 'OBD-Scan'; $desktop = [Environment]::GetFolderPath('Desktop'); $s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $desktop 'OBD Scan.lnk')); $s.TargetPath = Join-Path $dest 'Run-OBD-Scan.bat'; $s.WorkingDirectory = $dest; $s.Save() }"
if errorlevel 1 goto shortcut_failed

echo.
echo All set^! You can now use the OBD Scan icon on your Desktop.
echo.
pause
exit /b 0

:pip_failed
echo.
echo The app pieces did not install. The message above is the reason.
echo.
pause
exit /b 1

:shortcut_failed
echo.
echo The app is installed, but the Desktop shortcut could not be created.
echo You can still start it by double-clicking Run-OBD-Scan.bat in
echo %DEST%
echo.
pause
exit /b 1

:FindPython
set "PYTHON="
call :AcceptPy
if defined PYTHON exit /b 0
call :AcceptCommand python
if defined PYTHON exit /b 0
call :AcceptFile "C:\Python\Python310\python.exe"
if defined PYTHON exit /b 0
call :AcceptFile "%LocalAppData%\Programs\Python\Python312\python.exe"
if defined PYTHON exit /b 0
call :AcceptFile "%LocalAppData%\Programs\Python\Python311\python.exe"
exit /b 0

:AcceptPy
where py >nul 2>&1
if errorlevel 1 exit /b 0
set "PICK="
for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do set "PICK=%%P"
if not defined PICK exit /b 0
echo !PICK! | findstr /i "spyder" >nul
if not errorlevel 1 exit /b 0
call :AcceptFile "!PICK!"
exit /b 0

:AcceptCommand
where %~1 >nul 2>&1
if errorlevel 1 exit /b 0
for /f "delims=" %%P in ('where %~1') do call :AcceptFile "%%P" & if defined PYTHON goto accept_command_done
:accept_command_done
exit /b 0

:AcceptFile
set "CANDIDATE=%~1"
if not exist "%CANDIDATE%" exit /b 0
echo %CANDIDATE% | findstr /i "spyder WindowsApps" >nul
if not errorlevel 1 exit /b 0
"%CANDIDATE%" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 exit /b 0
"%CANDIDATE%" -m pip --version >nul 2>&1
if errorlevel 1 exit /b 0
set "PYTHON=%CANDIDATE%"
exit /b 0
