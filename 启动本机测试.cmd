@echo off
setlocal
cd /d "%~dp0"
python -B -m ugvideo.local_test open
if errorlevel 1 pause
