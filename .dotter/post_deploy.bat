@echo off
python scripts\installer\clash_verge.py
if errorlevel 1 exit /b 1
python scripts\installer\rustdesk.py
