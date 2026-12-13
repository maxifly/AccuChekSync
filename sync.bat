@echo off
cd /d "%~dp0"
python sync.py
if errorlevel 1 echo Synchronization failed.
pause
