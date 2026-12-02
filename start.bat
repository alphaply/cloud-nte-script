@echo off
setlocal EnableExtensions DisableDelayedExpansion
powershell.exe -NoLogo -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0scripts\start_windows.ps1" %*
set "result=%errorlevel%"
if not "%result%"=="0" if "%~1"=="" if not defined CI pause
exit /b %result%
