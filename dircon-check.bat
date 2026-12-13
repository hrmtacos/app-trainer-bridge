@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Setup hasn't been run yet in this folder. Running setup.bat first...
  echo.
  call setup.bat
  if not exist ".venv\Scripts\python.exe" exit /b 1
)
".venv\Scripts\python.exe" trainer_bridge.py dircon-check %*
pause
