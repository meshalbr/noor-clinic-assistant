"""Model client: any OpenAI-compatible endpoint, with a fallback model, retries and a circuit breaker.

Reliability:
- hard timeout per call; at most 2 quick retries on 429/5xx; then the fallback model
- a 429 that says "come back in more than a few seconds" (a used-up per-day or per-minute quota) is not retried:
  the model is paused for that long and the fallback answers at once (seen live: two pointless retries added
  ~8 s to every customer message while the primary's daily quota was used up)
- circuit breaker: after 3 failures in a row a model is skipped for 60 s (no customer waits on a dead provider)
- every switch to a fallback is logged with the reason
- when both models are down the agent answers from fixed text and hands over to staff (see agent.py)

Cost:
- temperature 0 and an output cap
- the static part of the prompt is sent first and identically every time, so providers that cache prompt
  prefixes (Groq, OpenAI, others) bill it at a discount; cached tokens are counted in the dashboard
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from ..core.metrics import METRICS

log = logging.getLogger("assistant.llm")
QUICK_RETRY_MAX_S = 4      # a 429 asking for a longer wait is a used-up quota: pause the model, use the fallback
PAUSE_MAX_S = 3600


class LLMError(RuntimeError):
    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after   # seconds the provider asked us to wait (429), if it said


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: Any


@dataclass
class Turn:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    model: str = ""
    invalid_call: str | None = None   # the provider rejected the model's own tool call (a model mistake)


class Endpoint:
    def __init__(self, spec: dict, timeout: float):
        self.base_url = spec["base_url"].rstrip("/")
        self.model = spec["model"]
        self.key_env = spec.get("api_key_env")
        self.timeout = timeout
        self.failures = 0
        self.open_until = 0.0

    def available(self) -> bool:
        return time.monotonic() >= self.open_until

    def ok(self):
        self.failures = 0

    def failed(self, retry_after: float | None = None):
        self.failures += 1
        if retry_after:
            self.open_until = max(self.open_until, time.monotonic() + min(retry_after, PAUSE_MAX_S))
        elif self.failures >= 3:
            self.open_until = time.monotonic() + 60


class LLM:
    def __init__(self, cfg: dict, transport: httpx.BaseTransport | None = None):
        t = float(cfg.get("timeout_seconds", 25))
        specs = [cfg["primary"]] + ([cfg["fallback"]] if cfg.get("fallback") else []) + list(cfg.get("more_fallbacks") or [])
        self.endpoints = [Endpoint(s, t) for s in specs]
        self.max_tokens = int(cfg.get("max_output_tokens", 600))
        self.temperature = float(cfg.get("temperature", 0))
        self.http = httpx.Client(timeout=t, transport=transport)

    def complete(self, messages: list[dict], tools: list[dict]) -> Turn:
        errors = []
        for i, ep in enumerate(self.endpoints):
            if not ep.available():
                METRICS.inc("noor_llm_calls_total", {"model": ep.model, "outcome": "skipped"})
                errors.append(f"{ep.model}: circuit open")
                continue
            t0 = time.monotonic()
            try:
                turn = self._call(ep, messages, tools)
                ep.ok()
                turn.usage["fallback"] = i > 0
                if errors:
                    log.warning("fallback to %s because %s", ep.model, "; ".join(errors))
                METRICS.inc("noor_llm_calls_total", {"model": ep.model, "outcome": "ok"})
                METRICS.observe("noor_llm_seconds", time.monotonic() - t0, {"model": ep.model})
                METRICS.inc("noor_llm_tokens_total", {"model": ep.model, "direction": "in"}, turn.usage.get("in", 0))
                METRICS.inc("noor_llm_tokens_total", {"model": ep.model, "direction": "out"}, turn.usage.get("out", 0))
                return turn
            except LLMError as e:
                ep.failed(e.retry_after)
                METRICS.inc("noor_llm_calls_total", {"model": ep.model, "outcome": "error"})
                errors.append(f"{ep.model}: {e}")
        raise LLMError("; ".join(errors))

    def _call(self, ep: Endpoint, messages, tools) -> Turn:
        key = os.environ.get(ep.key_env, "") if ep.key_env else ""
        if ep.key_env and not key:
            raise LLMError(f"missing key {ep.key_env}")
        body = {"model": ep.model, "messages": messages, "temperature": self.temperature, "max_tokens": self.max_tokens}
        if tools:
            body["tools"] = tools
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        for attempt in range(3):
            try:
                r = self.http.post(f"{ep.base_url}/chat/completions", json=body, headers=headers)
            except httpx.HTTPError as e:
                if attempt == 2:
                    raise LLMError(type(e).__name__) from e
                time.sleep(0.5 * (attempt + 1))
                continue
            if r.status_code == 200:
                return self._parse(r.json(), ep.model)
            if r.status_code == 400:
                try:
                    err = r.json().get("error") or {}
                except ValueError:
                    err = {}
                if err.get("code") == "tool_use_failed":
                    return Turn(None, [], {}, ep.model, invalid_call=str(err.get("message", ""))[:300])
            ra = r.headers.get("retry-after", "")
            wait = float(ra) if ra.replace(".", "", 1).isdigit() else None
            if r.status_code == 429 and wait is not None and wait > QUICK_RETRY_MAX_S:
                raise LLMError(f"HTTP 429 {self._why(r)}, paused {wait:.0f}s", retry_after=wait)
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(min(wait if wait is not None else 1.0 * (attempt + 1), QUICK_RETRY_MAX_S))
                continue
            raise LLMError(f"HTTP {r.status_code} {self._why(r)}".strip())
        raise LLMError("retries exhausted")

    @staticmethod
    def _why(r: httpx.Response) -> str:
        """Short reason from the provider's error body, e.g. "tokens per day (TPD)" (never the whole body: it may echo input)."""
        try:
            msg = str((r.json().get("error") or {}).get("message", ""))
        except ValueError:
            return ""
        for kind in ("tokens per day", "requests per day", "tokens per minute", "requests per minute"):
            if kind in msg.lower():
                return f"({kind})"
        return ""

    @staticmethod
    def _parse(data: dict, model: str) -> Turn:
        msg = data["choices"][0]["message"]
        u = data.get("usage") or {}
        cached = ((u.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0
        usage = {"in": int(u.get("prompt_tokens") or 0), "out": int(u.get("completion_tokens") or 0), "cached": int(cached)}
        calls = []
        for c in msg.get("tool_calls") or []:
            args = c["function"].get("arguments") or "{}"
            try:
                args = json.loads(args) if isinstance(args, str) else args
            except json.JSONDecodeError:
                pass
            calls.append(ToolCall(c.get("id") or f"c{len(calls)}", c["function"]["name"], args))
        return Turn(msg.get("content"), calls, usage, model)
