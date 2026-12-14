@echo off
rem Starts the Clinic Assistant on this laptop. Customer chat: http://127.0.0.1:8790/   Staff: http://127.0.0.1:8790/admin
rem Operator (all clients): http://operator.localhost:8790/   (account: python -m assistant.cli operator-init <name>)
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo No Python environment yet. In this folder run: uv venv --python 3.12  then: uv pip install -r requirements.txt
  pause
  exit /b 1
)
if not exist .env (
  echo No .env file yet. Copy .env.example to .env and put your GROQ_API_KEY in it.
  pause
  exit /b 1
)
start "" http://127.0.0.1:8790/
"%~dp0.venv\Scripts\python.exe" -m uvicorn assistant.api.platform:app --host 127.0.0.1 --port 8790
pause
