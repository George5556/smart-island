@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

set "APP_VERSION=1.0.0"
set "PORTABLE_ZIP=dist\SmartIsland-%APP_VERSION%-portable.zip"
set "INSTALLER=dist\installer\DOROGOY-ISLAND-Setup-%APP_VERSION%.exe"
set "CHECKSUMS=dist\SHA256SUMS.txt"

echo ============================================================
echo  DOROGOY ISLAND - building release %APP_VERSION%
echo ============================================================

call build_exe.bat
if errorlevel 1 goto :failure

call build_installer.bat
if errorlevel 1 goto :failure

echo.
echo Creating portable zip...
if exist "%PORTABLE_ZIP%" del /f /q "%PORTABLE_ZIP%"
powershell -NoProfile -Command ^
  "Compress-Archive -Path 'dist\SmartIsland.exe','README.md','LICENSE','THIRD_PARTY_NOTICES.md' -DestinationPath '%PORTABLE_ZIP%' -Force"
if errorlevel 1 goto :failure

echo Writing SHA256SUMS.txt...
powershell -NoProfile -Command ^
  "$files = @('%INSTALLER%','%PORTABLE_ZIP%'); $lines = foreach ($file in $files) { $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash.ToLower(); '{0}  {1}' -f $hash, (Split-Path $file -Leaf) }; Set-Content -Path '%CHECKSUMS%' -Value $lines -Encoding ASCII"
if errorlevel 1 goto :failure

echo.
echo Copying installer to Desktop...
set "INSTALLER_ABS=%CD%\%INSTALLER%"
powershell -NoProfile -Command ^
  "$desktop = [Environment]::GetFolderPath('Desktop'); $destination = Join-Path $desktop 'DOROGOY-ISLAND-Setup-%APP_VERSION%.exe'; Copy-Item -LiteralPath $env:INSTALLER_ABS -Destination $destination -Force; Write-Output ('  ' + $destination)"
if errorlevel 1 goto :failure

echo.
echo ============================================================
echo  Release files:
echo    %CD%\%INSTALLER%
echo    %CD%\%PORTABLE_ZIP%
echo    %CD%\%CHECKSUMS%
echo ============================================================
echo.
exit /b 0

:failure
echo.
echo [ERROR] Release build failed.
pause
exit /b 1
