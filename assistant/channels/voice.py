"""Voice notes: speech to text with Whisper (Groq, the same provider as the chat model), so a patient can talk to the
assistant on WhatsApp. The audio is kept in memory only (never written to disk or the database) and is limited in
size; the text is then handled exactly like a typed message (same checks, same rules)."""

from __future__ import annotations

import httpx

from ..core import logs

log = logs.get("voice")
URL = "https://api.groq.com/openai/v1/audio/transcriptions"


class Transcriber:
    def __init__(self, cfg, transport: httpx.BaseTransport | None = None):
        self.key = cfg.secret("GROQ_API_KEY")
        self.http = httpx.Client(timeout=40, transport=transport)

    def __call__(self, audio: bytes, mime: str = "audio/ogg") -> str | None:
        if not self.key or not audio:
            return None
        ext = {"audio/ogg": "ogg", "audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/aac": "m4a", "audio/amr": "amr", "audio/wav": "wav", "audio/webm": "webm"}
        name = "voice." + ext.get(mime.split(";")[0].strip(), "ogg")
        try:
            r = self.http.post(URL, headers={"Authorization": "Bearer " + self.key},
                               files={"file": (name, audio, mime.split(";")[0])},
                               data={"model": "whisper-large-v3", "temperature": "0", "response_format": "json"})
        except httpx.HTTPError as e:
            log.warning("transcription failed: %s", type(e).__name__)
            return None
        if r.status_code != 200:
            log.warning("transcription failed: HTTP %s", r.status_code)
            return None
        text = (r.json().get("text") or "").strip()
        return text[:1000] or None
