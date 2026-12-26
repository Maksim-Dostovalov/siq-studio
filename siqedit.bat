@echo off
rem SIQ Studio launcher for Windows. Double-click it, or drop a .siq file on it.
where pyw >nul 2>nul
if not errorlevel 1 (
  start "" pyw -3 "%~dp0siqedit.py" %*
  exit /b
)
where pythonw >nul 2>nul
if not errorlevel 1 (
  start "" pythonw "%~dp0siqedit.py" %*
  exit /b
)
echo Python 3 was not found. Install it from https://www.python.org/downloads/windows/
echo and start SIQ Studio again.
pause
