@echo off
rem Undoes install-windows.cmd: stops the bridge, removes it from the login and
rem deletes SpottyTube's settings, log and download cache. It offers to remove
rem the programs the installer added. Double-click it, or run it in a terminal.
setlocal
cd /d "%~dp0"
set "CODE=0"

call "%~dp0installers\find_python.cmd"
if not defined PY goto :no_python
"%PY%" "%~dp0installers\windows.py" --uninstall
set "CODE=%errorlevel%"
goto :done

:no_python
rem Without Python no bridge can be running: remove the login entry and the
rem data folders at their default places.
reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v "SpottyTube bridge" /f >nul 2>nul
if errorlevel 1 (echo absent  autostart entry) else (echo removed autostart entry)
for %%d in ("%APPDATA%\spottytube" "%LOCALAPPDATA%\spottytube" "%USERPROFILE%\.hermes\cache\spotykach") do (
    if exist %%d (rd /s /q %%d && echo removed %%~d)
)

:done
echo.
pause
exit /b %CODE%
