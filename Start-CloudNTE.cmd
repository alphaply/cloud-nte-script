@echo off
cd /d "%~dp0"
if not exist "dist\CloudNTE\CloudNTE.exe" (
  echo Build the Windows package first with scripts\build_windows.ps1
  pause
  exit /b 1
)
"dist\CloudNTE\CloudNTE.exe" --data-dir "%~dp0.data" --open
