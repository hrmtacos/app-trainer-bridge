@echo off
setlocal
cd /d "%~dp0"
echo === Trainer Bridge setup ===
echo Folder: %CD%
echo.

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo Python was not found.
  echo Install Python 3.12 or newer from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH" during install. Then run setup.bat again.
  pause & exit /b 1
)

%PY% -c "import sys; assert sys.version_info >= (3,10), sys.version" >nul 2>nul
if errorlevel 1 (
  echo Your Python is too old or is the Microsoft Store placeholder.
  echo Install Python 3.12 or newer from https://www.python.org/downloads/
  pause & exit /b 1
)
for /f "delims=" %%v in ('%PY% -c "import sys; print(sys.version.split()[0])"') do echo Using Python %%v

if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment...
  %PY% -m venv .venv
  if errorlevel 1 ( echo Could not create the virtual environment. & pause & exit /b 1 )
)

echo Installing packages (about a minute)...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 ( echo. & echo Package install failed. Scroll up for the error. & pause & exit /b 1 )

".venv\Scripts\python.exe" -c "import mss, PIL, numpy, winrt.windows.media.ocr, winrt.windows.devices.bluetooth.genericattributeprofile, openant, usb, libusb_package" 
if errorlevel 1 ( echo. & echo Packages installed but failed to load. Scroll up for the error. & pause & exit /b 1 )

echo.
echo Setup complete. Next: run simulate.bat to test pairing, then calibrate.bat.
pause
