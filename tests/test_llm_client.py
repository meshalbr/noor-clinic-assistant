"""The model client against a fake provider: quotas, retries and the switch to the fallback model."""

import json
import time

import httpx

from assistant.ai.llm import LLM

OK_BODY = {"choices": [{"message": {"content": "تمام"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 2}}
TPD_BODY = {"error": {"message": "Rate limit reached for model `primary` on tokens per day (TPD): Limit 200000, Used 199000",
                      "type": "tokens", "code": "rate_limit_exceeded"}}


def client(handler):
    cfg = {"primary": {"base_url": "https://fake/v1", "model": "primary"},
           "fallback": {"base_url": "https://fake/v1", "model": "backup"}}
    return LLM(cfg, transport=httpx.MockTransport(handler))


def test_used_up_quota_goes_to_the_fallback_at_once_and_pauses_the_primary(caplog):
    """Seen live: retrying a model whose daily quota was gone added ~8 s to every customer message."""
    calls = []

    def handler(req):
        model = json.loads(req.content)["model"]
        calls.append(model)
        if model == "primary":
            return httpx.Response(429, json=TPD_BODY, headers={"retry-after": "600"})
        return httpx.Response(200, json=OK_BODY)

    llm = client(handler)
    t0 = time.monotonic()
    turn = llm.complete([{"role": "user", "content": "هلا"}], [])
    assert turn.content == "تمام" and turn.model == "backup"
    assert calls == ["primary", "backup"]                 # no retries of the used-up model
    assert time.monotonic() - t0 < 1                       # and no sleeping
    assert "tokens per day" in caplog.text                  # the reason is in the log

    llm.complete([{"role": "user", "content": "مرة ثانية"}], [])
    assert calls == ["primary", "backup", "backup"]         # paused: not even asked during the next 10 minutes


def test_short_rate_limit_is_still_retried():
    """A 429 that asks for a second or two is a burst: wait briefly and try the same model again."""
    seen = {"n": 0}

    def handler(req):
        seen["n"] += 1
        if seen["n"] == 1:
            return httpx.Response(429, json={"error": {"message": "tokens per minute"}}, headers={"retry-after": "0.1"})
        return httpx.Response(200, json=OK_BODY)

    turn = client(handler).complete([{"role": "user", "content": "هلا"}], [])
    assert turn.model == "primary" and seen["n"] == 2
