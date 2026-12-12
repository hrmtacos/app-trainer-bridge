@echo off
cd /d "%~dp0"
call .venv\Scripts\activate.bat
python trainer_bridge.py test-ocr %*
pause
