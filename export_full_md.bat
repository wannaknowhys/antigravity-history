@echo off
setlocal
rem Full export (Markdown only) via uv. Output: antigravity_export\full_<timestamp>_md
cd /d "%~dp0"
where uv >nul 2>&1 || set "PATH=%USERPROFILE%\.local\bin;%PATH%"
for /f "usebackq delims=" %%s in (`powershell -NoProfile -Command "(Get-Date).ToString('yyyy-MM-dd_HHmmss')"`) do set "TS=%%s"
if not defined TS (
    echo [ERROR] Could not determine timestamp. Is PowerShell available?
    pause
    exit /b 1
)
set "OUT=antigravity_export\full_%TS%_md"
echo Exporting (full, Markdown only) to: %OUT%
echo.
uv run aghistory export --full -f md -o "%OUT%" %*
set "EXITCODE=%ERRORLEVEL%"
echo.
if not "%EXITCODE%"=="0" (
    echo [FAILED] Export exited with code %EXITCODE%.
) else (
    echo [DONE] Export finished. Output: %CD%\%OUT%
)
pause
exit /b %EXITCODE%
