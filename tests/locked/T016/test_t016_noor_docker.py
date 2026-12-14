"""Locked tests for T016: Dockerfile, .dockerignore and docker-compose.yml (content rules; no Docker needed)."""
import json
import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]


def lines(name):
    text = (ROOT / name).read_text(encoding="utf-8-sig")
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]


class TestDockerfile(unittest.TestCase):
    def setUp(self):
        self.l = lines("Dockerfile")
        self.text = "\n".join(self.l)

    def test_base_image_first(self):
        self.assertEqual(self.l[0], "FROM python:3.12-slim")

    def test_requirements_before_code(self):
        i_req = self.l.index("COPY requirements.txt .")
        i_pip = self.l.index("RUN pip install --no-cache-dir -r requirements.txt")
        i_code = self.l.index("COPY assistant ./assistant")
        self.assertLess(i_req, i_pip)
        self.assertLess(i_pip, i_code)
        self.assertIn("COPY config ./config", self.l)
        self.assertIn("COPY web ./web", self.l)

    def test_no_secrets_copied(self):
        for ln in self.l:
            if ln.startswith("COPY"):
                self.assertNotIn(".env", ln)
                self.assertNotEqual(ln.split()[1], ".", f"copies the whole folder: {ln}")

    def test_non_root_port_health_env(self):
        self.assertIn("USER noor", self.l)
        self.assertLess(self.text.index("useradd"), self.text.index("USER noor"))
        self.assertIn("EXPOSE 8790", self.l)
        health = [ln for ln in self.l if ln.startswith("HEALTHCHECK")]
        self.assertEqual(len(health), 1)
        self.assertIn("/api/health", health[0])
        env = " ".join(ln for ln in self.l if ln.startswith("ENV"))
        self.assertIn("CLINIC_DB=/app/data/clinic.db", env)
        self.assertIn("CLINIC_LOG_DIR=/app/logs", env)

    def test_cmd_exact(self):
        cmd = [ln for ln in self.l if ln.startswith("CMD")]
        self.assertEqual(len(cmd), 1)
        self.assertEqual(json.loads(cmd[0][3:].strip()),
                         ["python", "-m", "uvicorn", "assistant.api.platform:app", "--host", "0.0.0.0", "--port", "8790"])
        self.assertEqual(self.l[-1], cmd[0])


class TestDockerignore(unittest.TestCase):
    def test_patterns(self):
        got = set(lines(".dockerignore"))
        need = {".git", ".venv", ".env", "data", "logs", "tenants", "backups", "reports", "tests",
                "__pycache__", "*.pyc", "*.db", "mlruns", ".task"}
        self.assertTrue(need <= got, f"missing: {sorted(need - got)}")


class TestCompose(unittest.TestCase):
    def setUp(self):
        self.c = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8-sig"))
        self.s = self.c["services"]["noor"]

    def test_service(self):
        self.assertEqual(self.s["build"], ".")
        self.assertIn("8790:8790", self.s["ports"])
        self.assertEqual(self.s["restart"], "unless-stopped")
        self.assertIn("host.docker.internal:host-gateway", self.s["extra_hosts"])

    def test_local_only_environment(self):
        env = self.s["environment"]
        self.assertEqual(env["CLINIC_LLM_BASE_URL"], "http://host.docker.internal:8080/v1")
        self.assertEqual(env["CLINIC_MODEL_PRIMARY"], "qwen3.8-27b")
        self.assertEqual(str(env["CLINIC_LLM_LOCAL_ONLY"]), "1")

    def test_volumes(self):
        self.assertIn("noor-data:/app/data", self.s["volumes"])
        self.assertIn("noor-logs:/app/logs", self.s["volumes"])
        self.assertIn("noor-data", self.c["volumes"])
        self.assertIn("noor-logs", self.c["volumes"])


if __name__ == "__main__":
    unittest.main()
