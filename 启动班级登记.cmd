@echo off
setlocal
cd /d "%~dp0"
python -B -m ugvideo.start_registry --lan --open
if errorlevel 1 pause
