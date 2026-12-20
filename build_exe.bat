@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

echo ============================================================
echo  Smart Island - building standalone SmartIsland.exe
echo ============================================================
echo.

set "PYTHON=py -3"
where py >nul 2>nul
if errorlevel 1 set "PYTHON=python"
%PYTHON% --version >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python not found. Install Python 3.11 or 3.12.
    goto :failure
)

echo [1/3] Upgrading pip...
%PYTHON% -m pip install --upgrade pip
if errorlevel 1 goto :failure

echo.
echo [2/3] Installing dependencies...
%PYTHON% -m pip install --upgrade "PyQt6>=6.6" "psutil>=5.9" "comtypes>=1.2" "pycaw>=20240226" "pywin32>=306" "winrt-runtime>=2.0" "winrt-Windows.Media.Control>=2.0" "winrt-Windows.Foundation>=2.0" "winrt-Windows.Foundation.Collections>=2.0" "winrt-Windows.Storage.Streams>=2.0" "pypresence>=4.3" "numpy>=1.26" "soundcard>=0.4.3" "pyinstaller>=6.3"
if errorlevel 1 goto :failure

echo.
echo [3/3] Building one-file SmartIsland.exe...
if exist build rmdir /s /q build

rem The running app keeps dist\SmartIsland.exe locked, so stop it first.
tasklist /fi "imagename eq SmartIsland.exe" 2>nul | find /i "SmartIsland.exe" >nul
if not errorlevel 1 (
    echo Closing running SmartIsland.exe...
    taskkill /f /im SmartIsland.exe >nul 2>nul
    timeout /t 2 /nobreak >nul
)

set "DELETE_ATTEMPTS=0"
:delete_old_exe
if not exist "dist\SmartIsland.exe" goto :build_exe
attrib -r -s -h "dist\SmartIsland.exe" >nul 2>nul
del /f /q "dist\SmartIsland.exe" >nul 2>nul
if not exist "dist\SmartIsland.exe" goto :build_exe
set /a DELETE_ATTEMPTS+=1
if %DELETE_ATTEMPTS% GEQ 10 goto :exe_locked
timeout /t 1 /nobreak >nul
goto :delete_old_exe

:exe_locked
echo.
echo [ERROR] Cannot replace dist\SmartIsland.exe - the file is still in use.
echo Close SmartIsland (tray icon - Exit) and run the build again.
goto :failure

:build_exe
echo Generating application icon...
%PYTHON% scripts\create_icon.py
if errorlevel 1 goto :failure

echo Building DOROGOY ISLAND...
%PYTHON% -m PyInstaller --noconfirm --clean SmartIsland.spec
if errorlevel 1 goto :failure

echo.
echo ============================================================
echo  Done! File: %CD%\dist\SmartIsland.exe
echo ============================================================
if exist "dist\SmartIsland.exe" (
    echo Size:
    for %%F in ("dist\SmartIsland.exe") do echo   %%~zF bytes
)
echo.
exit /b 0

:failure
echo.
echo [ERROR] Build failed. Check the messages above.
pause
exit /b 1
