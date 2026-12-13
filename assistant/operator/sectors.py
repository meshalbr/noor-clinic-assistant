"""One adapter per sector: how the operator dashboard reads a client's counts and works its switches. Today every
client is a clinic (the tenant apps of api/platform.py); a restaurant or hotel product plugs in its own adapter with
the same methods and the operator code does not change.

Privacy rule (SECURITY.md): an adapter returns COUNTS and fixed texts only. It never selects a name, an ID, a phone
number, a message text or an alert's detail.
"""

from __future__ import annotations

import time
from datetime import timedelta
from pathlib import Path

from ..core.config import load_config
from ..core.store import now_riyadh
from ..ops import open_alerts
from ..tenants import create_clinic, go_live, go_live_problems

# estimated AI price in SAR per million tokens (Groq gpt-oss-120b: $0.15 in, $0.075 cached, $0.75 out, x3.75);
# a client's settings may set llm.price_per_million_sar: {in, cached, out}
AI_PRICE_SAR = {"in": 0.5625, "cached": 0.28, "out": 2.8125}


class ClinicAdapter:
    sector, label = "clinic", "عيادة"

    def profile(self, app, paths: tuple[Path, Path] | None) -> dict:
        cfg, store = app.state.deps.cfg, app.state.store
        on_file = load_config(paths[0]).security["demo_mode"] if paths else cfg.security["demo_mode"]
        with store.db() as c:
            last = c.execute("SELECT MAX(seen_at) FROM conversations WHERE kind='customer' AND user_messages>0").fetchone()[0]
        return {"name": cfg.clinic["name"], "hosts": list(cfg.raw.get("hosts") or []), "live": not on_file,
                "restart_needed": bool(on_file) != bool(cfg.security["demo_mode"]),
                "assistant_on": store.setting("bot_enabled", "1") == "1", "last_activity": last}

    def usage(self, app, days: int = 30) -> dict:
        """Last `days` days, aggregates only."""
        cfg, store = app.state.deps.cfg, app.state.store
        since = time.time() - days * 86400
        first_day = (now_riyadh().date() - timedelta(days=days - 1)).isoformat()
        with store.db() as c:
            q = lambda sql, *a: c.execute(sql, a).fetchone()[0] or 0   # noqa: E731
            out = {
                "conversations": q("SELECT COUNT(*) FROM conversations WHERE kind='customer' AND user_messages>0 AND created_at>=?", since),
                "messages": q("SELECT COUNT(*) FROM messages m JOIN conversations c ON c.id=m.conversation_id "
                              "WHERE c.kind='customer' AND m.at>=?", since),
                "actions_by_assistant": q("SELECT COUNT(*) FROM appointments WHERE source='assistant' AND created_at>=?", since),
                "calls_answered": q("SELECT COUNT(*) FROM calls WHERE source='answered' AND at>=?", since),
                "open_handoffs": q("SELECT COUNT(*) FROM handoffs WHERE status='open'"),
                "open_alerts": q("SELECT COUNT(*) FROM alerts WHERE seen=0"),
            }
            ai = c.execute("SELECT SUM(llm_calls), SUM(tokens_in), SUM(cached_in), SUM(tokens_out) FROM usage_daily WHERE day>=?",
                           (first_day,)).fetchone()
        calls, t_in, cached, t_out = (int(x or 0) for x in ai)
        p = {**AI_PRICE_SAR, **(cfg.raw["llm"].get("price_per_million_sar") or {})}
        cost = ((t_in - cached) * p["in"] + cached * p["cached"] + t_out * p["out"]) / 1e6
        return {**out, "ai_calls": calls, "tokens_in": t_in, "tokens_out": t_out, "ai_cost_sar": round(cost, 2)}

    def alerts(self, app) -> list[dict]:
        """Unresolved alerts: kind, time and the fixed text (ops.ALERT_TEXT); never the detail column."""
        return [{"at": a["at"], "kind": a["kind"], "message": a["message"]} for a in open_alerts(app.state.store)]

    def set_assistant(self, app, on: bool, actor: str) -> None:
        """The client's own kill switch (the same one as its dashboard switch), audited in the client's log too."""
        store = app.state.store
        store.set_setting("bot_enabled", "1" if on else "0")
        with store.db() as c:
            store.audit(c, "operator:" + actor, "bot_enabled" if on else "bot_paused", None, {})

    def go_live_check(self, paths) -> dict:
        block, check = go_live_problems(load_config(paths[0]))
        return {"block": block, "check": check}

    def go_live(self, paths) -> list[str]:
        return go_live(*paths)   # raises ValueError with what blocks it

    def create(self, tenants_dir: Path, slug: str, name: str, host: str) -> str:
        return create_clinic(tenants_dir, slug, name, host)


SECTORS = {"clinic": ClinicAdapter()}


def adapter(sector: str):
    return SECTORS.get(sector) or SECTORS["clinic"]
