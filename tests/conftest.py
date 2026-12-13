import os
import sys
from pathlib import Path

os.environ["CLINIC_NO_AUTOAPP"] = "1"
os.environ["CLINIC_NO_SCHEDULER"] = "1"   # tests run the timer jobs by hand (reminders.run_once)
os.environ["CLINIC_LOG_DIR"] = str(Path(__file__).resolve().parents[1] / "logs" / "tests")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from assistant.ai.llm import LLMError, ToolCall, Turn  # noqa: E402
from assistant.api.app import create_app  # noqa: E402


class FakeLLM:
    """Scripted model: each item is a Turn, a callable(messages) -> Turn, or an exception to raise."""

    def __init__(self):
        self.script: list = []
        self.calls: list = []
        self.tools_seen: list = []
        self.endpoints = []

    def say(self, text):
        self.script.append(Turn(text, usage={"in": 100, "out": 20, "cached": 80}))
        return self

    def call(self, name, **args):
        self.script.append(Turn(None, [ToolCall(f"c{len(self.script)}", name, args)], usage={"in": 100, "out": 10}))
        return self

    def complete(self, messages, tools):
        self.calls.append(messages)
        self.tools_seen.append([t["function"]["name"] for t in tools])
        if not self.script:
            raise AssertionError("the model was called but nothing was scripted")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item(messages) if callable(item) else item


@pytest.fixture()
def env(tmp_path):
    llm = FakeLLM()
    app = create_app(db_path=tmp_path / "t.db", llm=llm)
    client = TestClient(app)
    return app, client, llm


def start(client):
    r = client.post("/api/chat")
    assert r.status_code == 200
    return r.json()["conversation"]


def send(client, cid, text):
    r = client.post(f"/api/chat/{cid}/message", json={"text": text})
    assert r.status_code == 200, r.text
    return r.json()


def verify_as(client, llm, cid, national_id):
    """Run the one-time-code flow for a demo patient and return the code shown in demo mode."""
    llm.call("start_verification", national_id=national_id).say("أرسلت لك رمز، اكتبه في المربع.")
    out = send(client, cid, f"رقم هويتي {national_id}")
    code = out["ui"]["verify"]["demo_code"]
    r = client.post(f"/api/chat/{cid}/verify", json={"code": code}).json()
    assert r["ok"], r
    return code


__all__ = ["FakeLLM", "LLMError", "start", "send", "verify_as"]
