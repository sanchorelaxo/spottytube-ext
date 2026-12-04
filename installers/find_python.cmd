@echo off
rem Sets PY to a Python 3.9 or newer for install-windows.cmd and
rem uninstall-windows.cmd, trying python, then the py launcher. The Microsoft
rem Store's python alias fails the version check, so it is skipped. With
rem --refresh it first reloads PATH from the registry, where winget adds Python.
rem No setlocal: PY and PATH are for the caller.

if "%~1"=="--refresh" (
    for /f "usebackq delims=" %%p in (`powershell -NoProfile -Command "[Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User')"`) do set "PATH=%%p"
)
set "PY="
for %%c in (python py) do (
    if not defined PY (
        %%c -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>nul && (
            for /f "delims=" %%p in ('%%c -c "import sys; print(sys.executable)"') do set "PY=%%p"
        )
    )
)
exit /b 0
