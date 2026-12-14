"""Locked tests for T015: CLINIC_LLM_BASE_URL, CLINIC_LLM_API_KEY_ENV and CLINIC_LLM_LOCAL_ONLY."""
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

from assistant.api.app import _build  # noqa: E402

VARS = ("CLINIC_LLM_BASE_URL", "CLINIC_LLM_API_KEY_ENV", "CLINIC_LLM_LOCAL_ONLY",
        "CLINIC_MODEL_PRIMARY", "CLINIC_MODEL_FALLBACK")


class TestLocalModelSwitch(unittest.TestCase):
    def setUp(self):
        self.saved = {k: os.environ.pop(k, None) for k in VARS}
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        for k, v in self.saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v
        self.tmp.cleanup()

    def endpoints(self):
        d = _build(None, str(pathlib.Path(self.tmp.name) / "x.db"), None)
        return d.bot.llm.endpoints

    def test_default_unchanged(self):
        eps = self.endpoints()
        self.assertGreaterEqual(len(eps), 2)
        self.assertTrue(eps[0].base_url.startswith("https://"))
        self.assertEqual(eps[0].key_env, "GROQ_API_KEY")

    def test_base_url_switch_drops_key(self):
        os.environ["CLINIC_LLM_BASE_URL"] = "http://host.docker.internal:8080/v1"
        os.environ["CLINIC_MODEL_PRIMARY"] = "qwen3.8-27b"
        eps = self.endpoints()
        self.assertEqual(eps[0].base_url, "http://host.docker.internal:8080/v1")
        self.assertEqual(eps[0].model, "qwen3.8-27b")
        self.assertIsNone(eps[0].key_env)
        self.assertGreaterEqual(len(eps), 2, "fallbacks stay unless LOCAL_ONLY is set")

    def test_key_env_restored(self):
        os.environ["CLINIC_LLM_BASE_URL"] = "http://127.0.0.1:8080/v1"
        os.environ["CLINIC_LLM_API_KEY_ENV"] = "LOCAL_LLM_KEY"
        self.assertEqual(self.endpoints()[0].key_env, "LOCAL_LLM_KEY")

    def test_local_only_has_one_endpoint(self):
        os.environ["CLINIC_LLM_BASE_URL"] = "http://127.0.0.1:8080/v1"
        os.environ["CLINIC_LLM_LOCAL_ONLY"] = "1"
        eps = self.endpoints()
        self.assertEqual(len(eps), 1)
        self.assertEqual(eps[0].base_url, "http://127.0.0.1:8080/v1")

    def test_empty_values_ignored(self):
        os.environ["CLINIC_LLM_BASE_URL"] = ""
        os.environ["CLINIC_LLM_LOCAL_ONLY"] = "0"
        eps = self.endpoints()
        self.assertTrue(eps[0].base_url.startswith("https://"))
        self.assertGreaterEqual(len(eps), 2)


if __name__ == "__main__":
    unittest.main()
