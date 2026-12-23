@echo off
if exist "%~dp0scripts\start_source.py" goto source
if exist "%~dp0dist\CloudNTE\CloudNTE.exe" goto packaged
:source
call "%~dp0start.bat" %*
exit /b %errorlevel%
:packaged
"%~dp0dist\CloudNTE\CloudNTE.exe" --data-dir "%~dp0.data" --open %*
exit /b %errorlevel%
