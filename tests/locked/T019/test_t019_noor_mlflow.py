"""T019 locked tests: benchmark results are logged as MLflow runs (scripts/track_bench.py)."""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HAS_MLFLOW = importlib.util.find_spec("mlflow") is not None

RESULT_A = {"model": "qwen3.8-27b", "calls": 15, "ok": 15, "errors": 0,
            "mean_seconds": 2.5, "p50_seconds": 2.4, "p95_seconds": 3.9,
            "tokens_out": 1500, "tokens_out_per_second": 40.0}
RESULT_B = {"model": "gpt-oss:20b", "calls": 15, "ok": 0, "errors": 15,
            "mean_seconds": None, "p50_seconds": None, "p95_seconds": None,
            "tokens_out": 0, "tokens_out_per_second": None}


class FakeTracker:
    def __init__(self):
        self.runs = {}
        self.order = []

    def start_run(self, name):
        rid = f"run{len(self.order) + 1}"
        self.runs[rid] = {"name": name, "params": {}, "metrics": {}, "ended": False}
        self.order.append(rid)
        return rid

    def log_param(self, run_id, key, value):
        self.runs[run_id]["params"][key] = value

    def log_metric(self, run_id, key, value):
        self.runs[run_id]["metrics"][key] = value

    def end_run(self, run_id):
        self.runs[run_id]["ended"] = True


def _mod():
    from scripts import track_bench
    return track_bench


class TestLogResults(unittest.TestCase):
    def test_one_run_per_result_named_after_model(self):
        t = FakeTracker()
        ids = _mod().log_results([RESULT_A, RESULT_B], t)
        self.assertEqual(ids, ["run1", "run2"])
        self.assertEqual(t.runs["run1"]["name"], "qwen3.8-27b")
        self.assertEqual(t.runs["run2"]["name"], "gpt-oss:20b")
        self.assertTrue(all(r["ended"] for r in t.runs.values()))

    def test_params_and_metrics(self):
        t = FakeTracker()
        _mod().log_results([RESULT_A], t)
        r = t.runs["run1"]
        self.assertEqual(r["params"], {"model": "qwen3.8-27b", "calls": 15})
        self.assertEqual(r["metrics"], {"ok": 15, "errors": 0, "mean_seconds": 2.5,
                                        "p50_seconds": 2.4, "p95_seconds": 3.9,
                                        "tokens_out": 1500, "tokens_out_per_second": 40.0})

    def test_none_metrics_are_skipped(self):
        t = FakeTracker()
        _mod().log_results([RESULT_B], t)
        self.assertEqual(t.runs["run1"]["metrics"], {"ok": 0, "errors": 15, "tokens_out": 0})

    def test_extra_keys_are_ignored(self):
        t = FakeTracker()
        _mod().log_results([dict(RESULT_A, note="hello")], t)
        self.assertNotIn("note", t.runs["run1"]["params"])
        self.assertNotIn("note", t.runs["run1"]["metrics"])

    def test_missing_model_is_an_error(self):
        bad = dict(RESULT_A)
        del bad["model"]
        with self.assertRaises(ValueError):
            _mod().log_results([bad], FakeTracker())


class TestMainFiles(unittest.TestCase):
    def test_main_reads_json_files_and_uses_given_tracker(self):
        with tempfile.TemporaryDirectory() as d:
            p1 = Path(d) / "a.json"
            p2 = Path(d) / "b.json"
            p1.write_text(json.dumps(RESULT_A), encoding="utf-8")
            p2.write_text(json.dumps(RESULT_B), encoding="utf-8")
            t = FakeTracker()
            ids = _mod().main([str(p1), str(p2)], tracker=t)
            self.assertEqual(ids, ["run1", "run2"])
            self.assertEqual(t.runs["run2"]["name"], "gpt-oss:20b")

    def test_script_does_not_import_mlflow_at_top(self):
        src = (ROOT / "scripts" / "track_bench.py").read_text(encoding="utf-8-sig")
        top = [ln for ln in src.splitlines() if ln.startswith(("import ", "from "))]
        self.assertFalse(any("mlflow" in ln for ln in top),
                         "mlflow must be imported inside MlflowTracker, so the core code runs without it")


class TestFilesAndDeps(unittest.TestCase):
    def test_requirements_dev(self):
        lines = (ROOT / "requirements-dev.txt").read_text(encoding="utf-8-sig").splitlines()
        lines = [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]
        self.assertIn("-r requirements.txt", lines)
        self.assertTrue(any(ln.startswith("mlflow==") for ln in lines), lines)

    def test_mlflow_not_in_runtime_requirements(self):
        txt = (ROOT / "requirements.txt").read_text(encoding="utf-8-sig").lower()
        self.assertNotIn("mlflow", txt)

    def test_gitignore_has_mlflow_files(self):
        lines = [ln.strip() for ln in (ROOT / ".gitignore").read_text(encoding="utf-8-sig").splitlines()]
        self.assertIn("mlruns/", lines)
        self.assertIn("mlflow.db", lines)


@unittest.skipUnless(HAS_MLFLOW, "mlflow is not installed (pip install -r requirements-dev.txt)")
class TestRealMlflow(unittest.TestCase):
    def test_runs_land_in_sqlite_store(self):
        from mlflow.tracking import MlflowClient
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            uri = "sqlite:///" + (Path(d) / "mlflow.db").as_posix()
            art = (Path(d) / "mlruns").as_uri()
            tracker = _mod().MlflowTracker(uri, "noor-test", artifact_location=art)
            ids = _mod().log_results([RESULT_A, RESULT_B], tracker)
            self.assertEqual(len(ids), 2)
            client = MlflowClient(tracking_uri=uri)
            exp = client.get_experiment_by_name("noor-test")
            self.assertIsNotNone(exp)
            run = client.get_run(ids[0])
            self.assertEqual(run.info.run_name, "qwen3.8-27b")
            self.assertEqual(run.data.params["model"], "qwen3.8-27b")
            self.assertAlmostEqual(run.data.metrics["p95_seconds"], 3.9)
            self.assertEqual(run.info.status, "FINISHED")
            # a second tracker on the same store reuses the experiment
            again = _mod().MlflowTracker(uri, "noor-test", artifact_location=art)
            _mod().log_results([RESULT_A], again)
            self.assertEqual(len(client.search_runs([exp.experiment_id])), 3)
            # release SQLite handles so the temp folder can be removed on Windows
            import gc
            del client, tracker, again
            gc.collect()


if __name__ == "__main__":
    unittest.main()
