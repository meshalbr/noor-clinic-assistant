"""Locked tests for T020: rejected (413) requests are counted; README explains local-model use."""
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
os.environ["CLINIC_NO_AUTOAPP"] = "1"
os.environ["CLINIC_NO_SCHEDULER"] = "1"
os.environ["CLINIC_LOG_DIR"] = str(ROOT / "logs" / "tests")
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from assistant.api.app import create_app  # noqa: E402
from assistant.core.metrics import METRICS  # noqa: E402


class NoModel:
    endpoints: list = []

    def complete(self, messages, tools):
        raise AssertionError("not used")


class TestTooLargeIsCounted(unittest.TestCase):
    def setUp(self):
        METRICS.reset()
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.client = TestClient(create_app(db_path=pathlib.Path(self.tmp.name) / "m.db", llm=NoModel()))

    def tearDown(self):
        self.client.close()
        self.tmp.cleanup()

    def test_413_counted_and_timed(self):
        r = self.client.post("/api/health", content=b"x" * 10, headers={"content-length": str(50 * 1024 * 1024)})
        self.assertEqual(r.status_code, 413)
        self.assertEqual(METRICS.get("noor_http_requests_total", {"method": "POST", "status": "413"}), 1)
        text = METRICS.render()
        self.assertIn('noor_http_request_seconds_count{method="POST"} 1', text)

    def test_normal_request_still_counted_once(self):
        self.client.get("/api/health")
        self.assertEqual(METRICS.get("noor_http_requests_total", {"method": "GET", "status": "200"}), 1)


class TestReadme(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / "README.md").read_text(encoding="utf-8-sig")
        cls.lines = cls.text.splitlines()

    def _section(self, heading):
        self.assertIn(heading, self.lines)
        start = self.lines.index(heading) + 1
        end = next((i for i in range(start, len(self.lines)) if self.lines[i].startswith("## ")), len(self.lines))
        return "\n".join(self.lines[start:end])

    def test_new_section_is_between_run_and_tests(self):
        h_run = self.lines.index("## How to run it")
        h_new = self.lines.index("## Run it on your own model server")
        h_tests = self.lines.index("## How to run the tests")
        self.assertTrue(h_run < h_new < h_tests)

    def test_section_content(self):
        s = self._section("## Run it on your own model server")
        for needle in ("CLINIC_LLM_BASE_URL", "CLINIC_MODEL_PRIMARY", "CLINIC_LLM_LOCAL_ONLY=1",
                       "docker compose up -d", "/api/metrics", "scripts/bench_llm.py",
                       "requirements-dev.txt", "scripts/track_bench.py", "mlflow ui",
                       ".github/workflows/ci.yml", "http://127.0.0.1:8080/v1"):
            self.assertIn(needle, s)

    def test_old_sections_kept(self):
        for h in ("## What is in this repo", "## How to run it", "## How to run the tests", "## Status", "## License"):
            self.assertIn(h, self.lines)
        self.assertIn("GROQ_API_KEY", self.text)


if __name__ == "__main__":
    unittest.main()
