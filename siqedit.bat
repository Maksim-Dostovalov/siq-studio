@echo off
rem SIQ Studio for Windows. Double-click this file, or drop a .siq package on it.
rem The first start downloads Python and ffmpeg into the "runtime" folder next to this file.
setlocal
set "PY=%~dp0runtime\python\pythonw.exe"
if not exist "%PY%" goto setup
if exist "%~dp0runtime\ffmpeg\ffmpeg.exe" goto run
if exist "%~dp0ffmpeg.exe" goto run
where ffmpeg >nul 2>nul
if not errorlevel 1 goto run

:setup
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup-windows.ps1"
if not exist "%PY%" exit /b 1

:run
start "" "%PY%" "%~dp0siqedit.py" %*
