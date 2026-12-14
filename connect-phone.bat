@echo off
rem A real phone call with Noor (free Twilio trial). Opens a small always-on-top window with the steps.
rem Uses the ONE Noor server (start.bat; started hidden if none runs) behind a tunnel: README "Going live".
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0scripts\phone_connect.py"
