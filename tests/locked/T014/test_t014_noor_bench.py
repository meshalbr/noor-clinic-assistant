"""Locked tests for T014: scripts/bench_llm.py."""
import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("CLINIC_LOG_DIR", str(ROOT / "logs" / "tests"))

import httpx  # noqa: E402

from assistant.ai.llm import LLM  # noqa: E402

spec = importlib.util.spec_from_file_location("bench_llm", ROOT / "scripts" / "bench_llm.py")
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)

KEYS = {"model", "calls", "ok", "errors", "mean_seconds", "p50_seconds", "p95_seconds",
        "tokens_out", "tokens_out_per_second"}


def ok_handler(request):
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}}],
                                     "usage": {"prompt_tokens": 9, "completion_tokens": 10}})


def make_llm(handler):
    return LLM({"primary": {"base_url": "http://bench.test/v1", "model": "qwen-test"},
                "timeout_seconds": 5}, transport=httpx.MockTransport(handler))


class FakeClock:
    """Each call of a model takes 1, 2, 3, ... seconds in turn."""

    def __init__(self):
        self.now = 0.0
        self.calls = 0
        self.step = 0

    def __call__(self):
        self.calls += 1
        if self.calls % 2 == 0:        # the 'after' reading
            self.step += 1
            self.now += self.step
        return self.now


class TestBenchmark(unittest.TestCase):
    def test_default_prompts(self):
        self.assertEqual(len(bench.DEFAULT_PROMPTS), 5)
        self.assertEqual(bench.DEFAULT_PROMPTS[1], "What are your opening hours on Friday?")
        self.assertEqual(bench.DEFAULT_PROMPTS[4], "كم سعر تنظيف الأسنان؟")

    def test_stats_with_fake_clock(self):
        clock = FakeClock()
        r = bench.run_benchmark(make_llm(ok_handler), ["a", "b"], runs=2, clock=clock)
        # durations 1, 2, 3, 4 seconds; 10 tokens each
        self.assertEqual(set(r), KEYS)
        self.assertEqual(clock.calls, 8)
        self.assertEqual((r["model"], r["calls"], r["ok"], r["errors"]), ("qwen-test", 4, 4, 0))
        self.assertEqual(r["mean_seconds"], 2.5)
        self.assertEqual(r["p50_seconds"], 2.0)
        self.assertEqual(r["p95_seconds"], 4.0)
        self.assertEqual(r["tokens_out"], 40)
        self.assertEqual(r["tokens_out_per_second"], 4.0)

    def test_all_errors(self):
        r = bench.run_benchmark(make_llm(lambda req: httpx.Response(401, json={})), ["a"], runs=3,
                                clock=FakeClock())
        self.assertEqual((r["calls"], r["ok"], r["errors"], r["tokens_out"]), (3, 0, 3, 0))
        for k in ("mean_seconds", "p50_seconds", "p95_seconds", "tokens_out_per_second"):
            self.assertIsNone(r[k])

    def test_main_writes_json(self):
        with tempfile.TemporaryDirectory() as d:
            out = pathlib.Path(d) / "res.json"
            r = bench.main(["--base-url", "http://bench.test/v1", "--model", "m9", "--runs", "1",
                            "--out", str(out)], transport=httpx.MockTransport(ok_handler))
            saved = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(saved, r)
            self.assertEqual((saved["model"], saved["calls"], saved["ok"]), ("m9", 5, 5))
            self.assertEqual(saved["tokens_out"], 50)


if __name__ == "__main__":
    unittest.main()
