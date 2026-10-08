@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\Setup.ps1" -Mode Uninstall
set "MATTE_EXIT=%ERRORLEVEL%"
if not "%MATTE_EXIT%"=="0" echo Uninstall did not complete. See the message above.
pause
exit /b %MATTE_EXIT%
