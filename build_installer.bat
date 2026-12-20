@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

echo ============================================================
echo  DOROGOY ISLAND - building Windows installer
echo ============================================================
echo.

set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" (
    echo [ERROR] Inno Setup 6 not found.
    echo Install it from https://jrsoftware.org/isinfo.php
    goto :failure
)

if not exist "dist\SmartIsland.exe" (
    echo Portable exe not found, building it first...
    call build_exe.bat
    if errorlevel 1 goto :failure
)

if not exist "LICENSE" (
    echo [ERROR] LICENSE not found.
    goto :failure
)
if not exist "THIRD_PARTY_NOTICES.md" (
    echo [ERROR] THIRD_PARTY_NOTICES.md not found.
    goto :failure
)

echo.
echo Building installer with Inno Setup...
"%ISCC%" "installer\DOROGOY-ISLAND.iss"
if errorlevel 1 goto :failure

echo.
echo ============================================================
echo  Done! File: %CD%\dist\installer\DOROGOY-ISLAND-Setup-2.1.0.exe
echo ============================================================
if exist "dist\installer\DOROGOY-ISLAND-Setup-2.1.0.exe" (
    for %%F in ("dist\installer\DOROGOY-ISLAND-Setup-2.1.0.exe") do echo   %%~zF bytes
)
echo.
exit /b 0

:failure
echo.
echo [ERROR] Installer build failed. Check the messages above.
pause
exit /b 1
