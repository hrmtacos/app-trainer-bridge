@echo off
cd /d "%~dp0"
echo Trainer Bridge uninstall
echo.
echo This removes the app's private Python environment (.venv) and the debug folder.
echo Your settings (config.json) and ride logs (logs\) are kept unless you choose to remove them.
echo Python itself and the ANT+ stick driver are not touched (see README).
echo.
set /p OK=Continue? (y/n): 
if /i not "%OK%"=="y" exit /b 0
if exist ".venv" rmdir /s /q ".venv" && echo Removed .venv
if exist "debug" rmdir /s /q "debug" && echo Removed debug
set /p ALL=Also delete settings and ride logs? (y/n): 
if /i "%ALL%"=="y" (
  if exist "config.json" del /q "config.json" && echo Removed config.json
  if exist "logs" rmdir /s /q "logs" && echo Removed logs
)
echo.
echo Done. You can now delete this folder entirely if you like.
pause
