# Noor: an AI receptionist for clinics

Noor is a computer program that does part of a clinic receptionist's job. A patient writes to the clinic, in Arabic
(including everyday Saudi Arabic) or in English, and Noor answers questions about the clinic, finds a free
appointment, and books, moves or cancels it. Noor never changes an appointment on its own: the patient has to press a
Confirm button first. When a question needs a person, Noor passes the conversation to the clinic's staff, who have
their own dashboard.

- Pictures and a demo video: https://github.com/meshalbr/noor-showcase
- Website: https://noor-assistant.pages.dev

## What is in this repo

| Folder or file | What it holds |
|---|---|
| `assistant/` | The program itself (Python, FastAPI): the conversation, booking rules, safety checks, patient files, the staff dashboard's server side, and one part per channel (website, WhatsApp, Instagram, Messenger, phone, SMS) |
| `web/` | The pages people see: the patient chat, the staff dashboard, the operator page, a browser test phone, and a small script that adds a chat button to any website |
| `tests/` | Automated tests (pytest). They use a scripted stand-in for the AI model, so they need no internet and no API key |
| `scripts/` | Helpers: checks against the real AI model, small windows that help connect WhatsApp, a phone number or SMS, and demo data |
| `config/clinic.yaml` | The settings of one made-up demo clinic: its facts, prices, rules, colours and AI model |
| `demo-site/` | A made-up clinic website with the chat button on it |
| `docs/install-on-your-website.md` | A short guide in Arabic for adding the chat button to a clinic's existing website |
| `start.bat`, `connect-*.bat` | Windows shortcuts. They use the project's own Python in `.venv` (make it with `python -m venv .venv`) |
| `SECURITY.md` | The safety and privacy rules, the real incidents behind them, and the test that checks each rule |

## How to run it

You need Python (it was tested with Python 3.11) and a free API key from Groq (console.groq.com).

```
python -m pip install -r requirements.txt
copy .env.example .env
```

Open `.env` and put your key after `GROQ_API_KEY=`. Then create a staff login (it asks for a password of 12 or more
characters) and start the server:

```
python -m assistant.cli add-user owner owner
python -m uvicorn assistant.api.platform:app --host 127.0.0.1 --port 8790
```

- Patient chat: http://127.0.0.1:8790/
- Staff dashboard: http://127.0.0.1:8790/admin

The demo clinic, its doctors and its patients are all made up. In demo mode the one-time code a patient would get on
their phone is shown on screen instead.

## Run it on your own model server

Noor can talk to any model server that speaks the OpenAI chat format, such as llama.cpp's `llama-server` or
Ollama, running on the clinic's own machine. Then patient messages never leave the clinic. Three settings
switch it:

| Setting | What it does |
|---|---|
| `CLINIC_LLM_BASE_URL` | The model server, for example `http://127.0.0.1:8080/v1` |
| `CLINIC_MODEL_PRIMARY` | The name of the model that server runs |
| `CLINIC_LLM_LOCAL_ONLY=1` | Turns off the cloud fallbacks, so messages go to that server only |

With Docker, when the model server runs on the same machine on port 8080:

```
docker compose up -d
```

To measure and watch it:

- `GET /api/metrics` gives request and model-call counts and timings in Prometheus text format.
- On a server the internet can reach, set `CLINIC_METRICS_TOKEN`; then /api/metrics answers only requests with the header `Authorization: Bearer <the token>`.
- `python scripts/bench_llm.py --base-url http://127.0.0.1:8080/v1 --model qwen3.8-27b --out bench-qwen.json`
  measures a model server: how fast it answers (p50, p95) and tokens per second.
- `python -m pip install -r requirements-dev.txt`, then
  `python scripts/track_bench.py bench-qwen.json bench-gptoss.json` saves each result as an MLflow run, and
  `mlflow ui --backend-store-uri sqlite:///mlflow.db` shows the runs side by side.
- Every push runs the tests and builds the Docker image on GitHub Actions (`.github/workflows/ci.yml`).

Measured on 14 Dec 2026 on one RTX 5060 Ti 16 GB, 5 clinic messages (Arabic and English) x 3 runs
(raw results in `bench/`):

| Model (served locally) | Answered | Typical reply (p50) | Slowest 5% (p95) | Tokens/s |
|---|---|---|---|---|
| Qwen3.8-27B, 3-bit, llama.cpp, thinking on | 15/15 | 10.1 s | 10.5 s | 29.6 |
| gpt-oss:20b, Ollama | 15/15 | 3.2 s | 12.1 s* | 77.9 |

\* includes loading the model into memory on the first call. This table measures speed only. Quality points the
other way: in the live suite of 3 Dec 2026 gpt-oss-20b got bookings wrong and was removed, while Qwen3.8-27B
passed 13 of 14 live checks (see the notes in `config/clinic.yaml`). So the accurate local model is too slow
with thinking on, and the fast one is not accurate enough: neither is ready as the only model yet.

## How the AI model was chosen

Before picking a model I built a separate test set (not public yet): 60 customer chats written in Saudi dialects
(Najdi, Hijazi, Eastern, Southern) and Modern Standard Arabic, for a made-up clinic, delivery service and
university. In each chat the model must use tools to do the real job, such as booking, moving or cancelling.
A chat passes only if the database ends in the right state, the answer has the right facts and the model asked
for consent before changing anything. Results, November 2026, one run per model:

| Model | Chats passed | Success |
|---|---|---|
| Qwen3.8-27B (Groq free tier) | 50/60 | 83% |
| gpt-oss-120b (Groq free tier) | 38/60 | 63% |
| gpt-oss-20b (Groq free tier) | 26/60 | 43% |
| ALLaM-2-7B (Groq free tier) | 7/60 | 12% |
| Qwen2.5-3B, 4-bit, on a laptop CPU | 7/60 | 12% |
| A model that does nothing (baseline) | 4/60 | 7% |

The test set narrowed the choice to two models, Qwen3.8-27B and gpt-oss-120b, and ruled out the rest. The final
pick was made inside Noor itself, with its safety checks around the model: in the live check of 3 Dec 2026
(14 checks: booking journeys and attacks, `scripts/live_check.py`) gpt-oss-120b passed 14/14 in 79 s and Qwen3.8-27B
13/14 in 110 s. So Noor uses gpt-oss-120b first and Qwen3.8-27B as the backup. The lesson: a model's score on its
own is not its score inside your product.

Limits: one run each at temperature 0, and two runs of the same model already disagree on several chats, so
differences of a few chats are noise. ALLaM, a model made for Arabic, made only one tool call in 60 chats: it
answered in good Arabic but did not do the task.

## How to run the tests

```
python -m pytest -q
```

On 14 December 2026 this copy ran 875 tests and all 875 passed. The full run takes about 2 minutes.

`scripts/live_check.py` and `scripts/live_suite.py` talk to the real AI model, so they need the API key and use it.

## Status

- Noor is a working product built by one student.
- No clinic uses it yet.
- WhatsApp, Instagram, Messenger, phone calls and SMS are built and covered by tests, but each one needs the clinic's
  own accounts (for example a Meta business account or a phone number) before it can go live.
- The code was written largely with an AI coding assistant (Claude Code), under my direction: I decided what it should
  do and I tested it.
- Before a real clinic uses it, patient data rules (the Saudi PDPL) need a model hosted in Saudi Arabia or legal
  clearance; see `SECURITY.md`.

## License

All rights reserved. See `LICENSE`.

You may read this code. You may not copy, reuse, change, share or sell it, or run it as a service, without my written
permission.
