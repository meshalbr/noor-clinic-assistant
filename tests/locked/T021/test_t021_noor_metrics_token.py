"""Locked tests for T021: /api/metrics can be locked with CLINIC_METRICS_TOKEN."""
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

TOKEN = "s3cret-metrics-token-for-tests"


class NoModel:
    endpoints: list = []

    def complete(self, messages, tools):
        raise AssertionError("not used")


class TestMetricsToken(unittest.TestCase):
    def setUp(self):
        self.saved = os.environ.pop("CLINIC_METRICS_TOKEN", None)
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.client = TestClient(create_app(db_path=pathlib.Path(self.tmp.name) / "m.db", llm=NoModel()))

    def tearDown(self):
        os.environ.pop("CLINIC_METRICS_TOKEN", None)
        if self.saved is not None:
            os.environ["CLINIC_METRICS_TOKEN"] = self.saved
        self.client.close()
        self.tmp.cleanup()

    def test_open_when_no_token_set(self):
        r = self.client.get("/api/metrics")
        self.assertEqual(r.status_code, 200)

    def test_missing_header_refused(self):
        os.environ["CLINIC_METRICS_TOKEN"] = TOKEN
        r = self.client.get("/api/metrics")
        self.assertEqual(r.status_code, 401)
        self.assertNotIn("noor_http_requests_total", r.text)

    def test_wrong_token_refused(self):
        os.environ["CLINIC_METRICS_TOKEN"] = TOKEN
        r = self.client.get("/api/metrics", headers={"Authorization": "Bearer wrong"})
        self.assertEqual(r.status_code, 401)

    def test_token_without_bearer_refused(self):
        os.environ["CLINIC_METRICS_TOKEN"] = TOKEN
        r = self.client.get("/api/metrics", headers={"Authorization": TOKEN})
        self.assertEqual(r.status_code, 401)

    def test_non_ascii_header_is_401_not_500(self):
        os.environ["CLINIC_METRICS_TOKEN"] = TOKEN
        r = self.client.get("/api/metrics", headers={"Authorization": b"Bearer \xc3\xa9\xc3\xa9"})
        self.assertEqual(r.status_code, 401)

    def test_right_token_allowed(self):
        os.environ["CLINIC_METRICS_TOKEN"] = TOKEN
        self.client.get("/api/health")
        r = self.client.get("/api/metrics", headers={"Authorization": "Bearer " + TOKEN})
        self.assertEqual(r.status_code, 200)
        self.assertIn("noor_http_requests_total", r.text)

    def test_health_stays_open(self):
        os.environ["CLINIC_METRICS_TOKEN"] = TOKEN
        self.assertEqual(self.client.get("/api/health").status_code, 200)

    def test_constant_time_compare_used(self):
        src = (ROOT / "assistant" / "api" / "app.py").read_text(encoding="utf-8-sig")
        self.assertIn("CLINIC_METRICS_TOKEN", src)
        self.assertIn("compare_digest", src)


class TestReadme(unittest.TestCase):
    def test_readme_mentions_token(self):
        lines = (ROOT / "README.md").read_text(encoding="utf-8-sig").splitlines()
        start = lines.index("## Run it on your own model server")
        end = lines.index("## How to run the tests")
        section = "\n".join(lines[start:end])
        self.assertIn("CLINIC_METRICS_TOKEN", section)
        self.assertIn("Authorization: Bearer", section)


if __name__ == "__main__":
    unittest.main()
