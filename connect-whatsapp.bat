@echo off
rem Connect Noor to WhatsApp (Meta test number). Opens a small always-on-top window with the steps.
rem Uses the ONE Noor server (start.bat; started hidden if none runs) behind a tunnel: README "Going live".
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0scripts\whatsapp_connect.py"
