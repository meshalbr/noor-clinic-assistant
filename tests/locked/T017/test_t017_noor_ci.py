"""Locked tests for T017: .github/workflows/ci.yml."""
import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]
WF = ROOT / ".github" / "workflows" / "ci.yml"


class TestWorkflow(unittest.TestCase):
    def setUp(self):
        self.w = yaml.safe_load(WF.read_text(encoding="utf-8-sig"))
        self.on = self.w.get("on", self.w.get(True))   # PyYAML reads the key `on` as True

    def test_triggers_and_permissions(self):
        self.assertEqual(self.w["name"], "CI")
        self.assertEqual(self.on["push"]["branches"], ["main"])
        self.assertIn("pull_request", self.on)
        self.assertEqual(self.w["permissions"], {"contents": "read"})

    def test_test_job(self):
        job = self.w["jobs"]["test"]
        self.assertEqual(job["runs-on"], "ubuntu-latest")
        uses = [s.get("uses", "") for s in job["steps"]]
        self.assertIn("actions/checkout@v4", uses)
        py = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/setup-python"))
        self.assertEqual(str(py["with"]["python-version"]), "3.12")
        runs = [s.get("run", "") for s in job["steps"]]
        self.assertIn("pip install -r requirements.txt", runs)
        self.assertTrue(any("python -m pytest" in r for r in runs))

    def test_docker_job_after_tests(self):
        job = self.w["jobs"]["docker"]
        self.assertEqual(job["needs"], "test")
        runs = "\n".join(s.get("run", "") for s in job["steps"])
        self.assertIn("docker build -t noor:ci .", runs)
        self.assertIn("/api/health", runs)
        self.assertIn("docker logs noor", runs)

    def test_no_secrets_used(self):
        self.assertNotIn("secrets.", WF.read_text(encoding="utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
