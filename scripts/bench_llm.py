"""Benchmark Noor's LLM client: latency (mean/p50/p95) and tokens per second over fixed clinic prompts."""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from assistant.ai.llm import LLM, LLMError  # noqa: E402

DEFAULT_PROMPTS: list[str] = [
    "أبي أحجز موعد عند طبيب الأسنان يوم الأحد",
    "What are your opening hours on Friday?",
    "عندي ألم في ضرسي من يومين، وش أسوي؟",
    "Can I cancel my appointment for tomorrow?",
    "كم سعر تنظيف الأسنان؟",
]


def _percentile(sorted_vals: list[float], q: float) -> float:
    return sorted_vals[math.ceil(q * len(sorted_vals)) - 1]


def run_benchmark(llm, prompts: list[str], runs: int, clock=time.perf_counter) -> dict:
    durations: list[float] = []
    tokens_total = 0
    ok = 0
    errors = 0
    calls = 0
    for _ in range(runs):
        for prompt in prompts:
            calls += 1
            t0 = clock()
            try:
                turn = llm.complete([{"role": "user", "content": prompt}], [])
            except LLMError:
                errors += 1
                continue
            t1 = clock()
            ok += 1
            durations.append(t1 - t0)
            tokens_total += int(turn.usage.get("out", 0))
    result: dict = {
        "model": llm.endpoints[0].model,
        "calls": calls,
        "ok": ok,
        "errors": errors,
        "mean_seconds": None,
        "p50_seconds": None,
        "p95_seconds": None,
        "tokens_out": tokens_total,
        "tokens_out_per_second": None,
    }
    if ok:
        s = sorted(durations)
        total = sum(s)
        result["mean_seconds"] = round(total / len(s), 3)
        result["p50_seconds"] = round(_percentile(s, 0.5), 3)
        result["p95_seconds"] = round(_percentile(s, 0.95), 3)
        result["tokens_out_per_second"] = round(tokens_total / total, 2)
    return result


def main(argv: list[str] | None = None, transport=None) -> dict:
    ap = argparse.ArgumentParser(description="Benchmark Noor's LLM client")
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--out", default="bench-results.json")
    ap.add_argument("--api-key-env", default=None)
    args = ap.parse_args(argv)
    primary = {"base_url": args.base_url, "model": args.model}
    if args.api_key_env is not None:
        primary["api_key_env"] = args.api_key_env
    llm = LLM({"primary": primary, "timeout_seconds": 120, "max_output_tokens": 300}, transport=transport)
    result = run_benchmark(llm, DEFAULT_PROMPTS, args.runs)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"model={result['model']} ok={result['ok']}/{result['calls']} "
          f"p50={result['p50_seconds']}s p95={result['p95_seconds']}s "
          f"tokens/s={result['tokens_out_per_second']}")
    return result


if __name__ == "__main__":
    main()
