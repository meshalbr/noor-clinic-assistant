@echo off
rem Connect an SMS provider for Noor's one-time codes and send yourself a test SMS. Opens a small always-on-top window.
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0scripts\sms_connect.py"
