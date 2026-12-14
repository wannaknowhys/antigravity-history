@echo off
setlocal
rem Default export (Markdown only, no thinking/full) via uv. Output: antigravity_export\<timestamp>_md
cd /d "%~dp0"
where uv >nul 2>&1 || set "PATH=%USERPROFILE%\.local\bin;%PATH%"
for /f "usebackq delims=" %%s in (`powershell -NoProfile -Command "(Get-Date).ToString('yyyy-MM-dd_HHmmss')"`) do set "TS=%%s"
if not defined TS (
    echo [ERROR] Could not determine timestamp. Is PowerShell available?
    pause
    exit /b 1
)
set "OUT=antigravity_export\%TS%_md"
echo Exporting (default, Markdown only) to: %OUT%
echo.
uv run aghistory export -f md -o "%OUT%" %*
set "EXITCODE=%ERRORLEVEL%"
echo.
if not "%EXITCODE%"=="0" (
    echo [FAILED] Export exited with code %EXITCODE%.
) else (
    echo [DONE] Export finished. Output: %CD%\%OUT%
)
pause
exit /b %EXITCODE%
