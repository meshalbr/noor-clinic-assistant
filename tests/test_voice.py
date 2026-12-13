"""channels/voice.py: Whisper request shape (fake provider)."""

import httpx

from assistant.channels.voice import Transcriber


def test_transcriber_sends_the_audio_to_whisper_and_returns_text(env):
    app, client, llm = env
    seen = []

    def provider(req):
        seen.append(req)
        return httpx.Response(200, json={"text": "  أبي موعد  "})
    t = Transcriber(app.state.deps.cfg, transport=httpx.MockTransport(provider))
    t.key = "k"
    assert t(b"OggS", "audio/ogg; codecs=opus") == "أبي موعد"
    assert str(seen[0].url).endswith("/audio/transcriptions") and b"whisper-large-v3" in seen[0].content
    assert seen[0].headers["authorization"] == "Bearer k"


def test_transcriber_failure_returns_nothing(env):
    app, client, llm = env
    t = Transcriber(app.state.deps.cfg, transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    t.key = "k"
    assert t(b"x") is None
