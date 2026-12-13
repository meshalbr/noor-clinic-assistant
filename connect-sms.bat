@echo off
rem Connect an SMS provider for Noor's one-time codes and send yourself a test SMS. Opens a small always-on-top window.
start "" "D:\envs\ssl\pythonw.exe" "%~dp0scripts\sms_connect.py"
