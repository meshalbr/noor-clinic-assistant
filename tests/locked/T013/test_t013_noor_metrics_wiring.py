"""Locked tests for T013: request and model-call metrics, served at /api/metrics."""
import os
import pathlib
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
os.environ["CLINIC_NO_AUTOAPP"] = "1"
os.environ["CLINIC_NO_SCHEDULER"] = "1"
os.environ["CLINIC_LOG_DIR"] = str(ROOT / "logs" / "tests")
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from assistant.ai.llm import LLM, LLMError  # noqa: E402
from assistant.api.app import create_app  # noqa: E402
from assistant.core.metrics import METRICS  # noqa: E402


def handler(request: httpx.Request) -> httpx.Response:
    if request.url.host == "primary.test":
        return httpx.Response(401, json={"error": {"message": "bad key"}})
    return httpx.Response(200, json={
        "choices": [{"message": {"role": "assistant", "content": "hello"}}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 5},
    })


def make_llm():
    cfg = {"primary": {"base_url": "http://primary.test/v1", "model": "m1"},
           "fallback": {"base_url": "http://fallback.test/v1", "model": "m2"}}
    return LLM(cfg, transport=httpx.MockTransport(handler))


class NoModel:
    endpoints: list = []

    def complete(self, messages, tools):
        raise AssertionError("not used")


class TestLLMMetrics(unittest.TestCase):
    def setUp(self):
        METRICS.reset()

    def test_error_then_fallback_ok(self):
        turn = make_llm().complete([{"role": "user", "content": "hi"}], [])
        self.assertEqual(turn.content, "hello")
        self.assertEqual(METRICS.get("noor_llm_calls_total", {"model": "m1", "outcome": "error"}), 1.0)
        self.assertEqual(METRICS.get("noor_llm_calls_total", {"model": "m2", "outcome": "ok"}), 1.0)
        self.assertEqual(METRICS.get("noor_llm_seconds", {"model": "m2"}), 1.0)
        self.assertEqual(METRICS.get("noor_llm_seconds", {"model": "m1"}), 0.0)
        self.assertEqual(METRICS.get("noor_llm_tokens_total", {"model": "m2", "direction": "in"}), 12.0)
        self.assertEqual(METRICS.get("noor_llm_tokens_total", {"model": "m2", "direction": "out"}), 5.0)

    def test_skipped_when_circuit_open(self):
        llm = make_llm()
        for ep in llm.endpoints:
            ep.open_until = time.monotonic() + 600
        with self.assertRaises(LLMError):
            llm.complete([{"role": "user", "content": "hi"}], [])
        self.assertEqual(METRICS.get("noor_llm_calls_total", {"model": "m1", "outcome": "skipped"}), 1.0)
        self.assertEqual(METRICS.get("noor_llm_calls_total", {"model": "m2", "outcome": "skipped"}), 1.0)


class TestHttpMetrics(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.client = TestClient(create_app(db_path=pathlib.Path(self.tmp.name) / "m.db", llm=NoModel()))
        METRICS.reset()

    def tearDown(self):
        self.client.close()
        self.tmp.cleanup()

    def test_requests_counted_and_served(self):
        self.assertEqual(self.client.get("/api/health").status_code, 200)
        self.assertEqual(self.client.get("/api/health").status_code, 200)
        self.assertEqual(self.client.get("/api/no-such-page").status_code, 404)
        self.assertEqual(METRICS.get("noor_http_requests_total", {"method": "GET", "status": "200"}), 2.0)
        self.assertEqual(METRICS.get("noor_http_requests_total", {"method": "GET", "status": "404"}), 1.0)
        self.assertEqual(METRICS.get("noor_http_request_seconds", {"method": "GET"}), 3.0)
        r = self.client.get("/api/metrics")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.headers["content-type"].startswith("text/plain"))
        self.assertIn('noor_http_requests_total{method="GET",status="200"} 2\n', r.text)
        self.assertIn("# TYPE noor_http_request_seconds summary\n", r.text)

    def test_no_path_label(self):
        self.client.get("/api/health")
        self.assertNotIn("path=", METRICS.render())


if __name__ == "__main__":
    unittest.main()
