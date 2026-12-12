@echo off
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  echo Python not found. Install Python 3.12 from python.org ^(tick "Add to PATH"^), then run this again.
  pause & exit /b 1
)
py -3 -m venv .venv || (echo Could not create virtual environment & pause & exit /b 1)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -r requirements.txt || (echo Install failed & pause & exit /b 1)
echo.
echo Setup complete. Next: run calibrate.bat while Rouvy is on screen.
pause
