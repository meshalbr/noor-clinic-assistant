"""Log LLM benchmark results (JSON files from scripts/bench_llm.py) as MLflow runs.

Usage:
    python scripts/track_bench.py bench-qwen.json bench-gptoss.json
"""
import argparse
import json
from pathlib import Path

PARAM_KEYS = ("model", "calls")
METRIC_KEYS = (
    "ok",
    "errors",
    "mean_seconds",
    "p50_seconds",
    "p95_seconds",
    "tokens_out",
    "tokens_out_per_second",
)


class MlflowTracker:
    def __init__(self, tracking_uri: str, experiment: str, artifact_location: str | None = None):
        from mlflow.tracking import MlflowClient

        self.client = MlflowClient(tracking_uri=tracking_uri)
        exp = self.client.get_experiment_by_name(experiment)
        if exp is None:
            self.experiment_id = self.client.create_experiment(
                experiment, artifact_location=artifact_location
            )
        else:
            self.experiment_id = exp.experiment_id

    def start_run(self, name) -> str:
        run = self.client.create_run(self.experiment_id, run_name=name)
        return run.info.run_id

    def log_param(self, run_id, key, value):
        self.client.log_param(run_id, key, value)

    def log_metric(self, run_id, key, value):
        self.client.log_metric(run_id, key, float(value))

    def end_run(self, run_id):
        self.client.set_terminated(run_id, "FINISHED")


def log_results(results: list[dict], tracker) -> list[str]:
    run_ids = []
    for result in results:
        if not result.get("model"):
            raise ValueError("benchmark result has no model")
        run_id = tracker.start_run(result["model"])
        for key in PARAM_KEYS:
            if key in result:
                tracker.log_param(run_id, key, result[key])
        for key in METRIC_KEYS:
            if key in result and result[key] is not None:
                tracker.log_metric(run_id, key, result[key])
        tracker.end_run(run_id)
        run_ids.append(run_id)
    return run_ids


def main(argv: list[str] | None = None, tracker=None) -> list[str]:
    parser = argparse.ArgumentParser(
        description="Log LLM benchmark JSON files as MLflow runs."
    )
    parser.add_argument("files", nargs="+", help="benchmark JSON files from scripts/bench_llm.py")
    parser.add_argument("--tracking-uri", default="sqlite:///mlflow.db")
    parser.add_argument("--experiment", default="noor-llm-bench")
    args = parser.parse_args(argv)

    results = [json.loads(Path(f).read_text(encoding="utf-8")) for f in args.files]
    if tracker is None:
        tracker = MlflowTracker(args.tracking_uri, args.experiment)
    run_ids = log_results(results, tracker)
    for result, run_id in zip(results, run_ids):
        print(f"logged {result['model']} -> run {run_id}")
    return run_ids


if __name__ == "__main__":
    main()
