"""Check that each configured model answers and accepts the tool definitions (one tiny call each).

    python scripts/model_probe.py
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from assistant.ai.llm import LLM, LLMError  # noqa: E402
from assistant.clinic_tools.tools import TOOLS  # noqa: E402
from assistant.core.config import load_config, load_env_file  # noqa: E402

load_env_file(ROOT / ".env")
cfg = load_config()
tools = [t.schema() for t in TOOLS.values()]
msgs = [{"role": "system", "content": "You are a clinic assistant. Use search_slots for appointment questions."},
        {"role": "user", "content": "أبي موعد أسنان أقرب وقت"}]
for ep in LLM(cfg["llm"]).endpoints:
    one = LLM({"primary": {"base_url": ep.base_url, "model": ep.model, "api_key_env": ep.key_env}, "timeout_seconds": 30,
               "max_output_tokens": 300})
    try:
        t = one.complete(msgs, tools)
        print(f"{ep.model:28s} OK   tools={[c.name for c in t.tool_calls]} text={(t.content or '')[:60]!r} usage={t.usage}")
    except LLMError as e:
        print(f"{ep.model:28s} FAIL {str(e)[:200]}")
print("keys present:", {k: bool(os.environ.get(k)) for k in ("GROQ_API_KEY", "GEMINI_API_KEY")})
