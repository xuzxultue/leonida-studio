@echo off
rem Leonida Studio - opens the editor as an app window (same as the desktop shortcut)
cd /d "%~dp0app"
if exist "%~dp0app\venv\Scripts\pythonw.exe" (start "" "%~dp0app\venv\Scripts\pythonw.exe" launcher.pyw) else (start "" pyw -3 launcher.pyw)
