@echo off
rem SpottyTube installer for Windows. Double-click it, or run it in a terminal.
rem It makes sure Python works, installing it with winget if needed, then hands
rem over to installers\windows.py. Options are passed on, for example:
rem   install-windows.cmd --no-autostart
setlocal
cd /d "%~dp0"
set "CODE=1"
set "EXTRA="

call "%~dp0installers\find_python.cmd"
if not defined PY (
    where winget >nul 2>nul
    if errorlevel 1 (
        echo Python is missing, and so is winget to install it.
        echo Install Python 3 from https://www.python.org/downloads/ and run this again.
        goto :done
    )
    echo install Python 3.13, a download of about 30 MB ^(winget install Python.Python.3.13^)
    winget install --id Python.Python.3.13 --exact --source winget --scope user --accept-source-agreements --accept-package-agreements --disable-interactivity
    call "%~dp0installers\find_python.cmd" --refresh
    set "EXTRA=--installed-python"
)
if not defined PY (
    echo Python is installed, but this window can't see it yet.
    echo Close this window and run install-windows.cmd again.
    goto :done
)

"%PY%" "%~dp0installers\windows.py" %EXTRA% %*
set "CODE=%errorlevel%"

:done
echo.
pause
exit /b %CODE%
