"""Changes (book, cancel, reschedule): proposed by the model, executed only by the customer's Confirm button.

Why: models skip "ask before changing" (the Saudi Agent Reliability Lab measured 3-20 % of runs acting without
consent), and a manipulated model can try to change data (Chevrolet's bot "agreed" to sell a car for $1).
Here the model cannot execute anything. It proposes; the server checks the proposal against the rules and the
customer's identity, writes the summary itself from the real data, and waits for the button.

- one pending change per conversation; a new proposal replaces the old one
- proposals expire after 15 minutes
- execution re-checks everything inside one transaction (the slot may have been taken meanwhile)
- a double click cannot run it twice (status moves pending -> running atomically)
"""

from __future__ import annotations

import json
import secrets
import time

from ..clinic_tools.policy import arrive_text
from ..clinic_tools.tools import TOOLS, ToolError, compact
from ..core import logs
from .i18n import refused

log = logs.get("actions")
EXPIRES_MINUTES = 15


class ActionsMixin:
    """Mixed into Assistant (ai/agent.py): uses self.store, self._load, self._ctx, self._log, self._note."""

    def propose(self, conv: dict, ctx, name: str, p, ui: dict) -> dict:
        tool = TOOLS[name]
        summary = tool.check(ctx, p)            # raises ToolError when not allowed
        aid = secrets.token_urlsafe(12)
        with self.store.tx() as c:
            c.execute("UPDATE pending_actions SET status='replaced' WHERE conversation_id=? AND status='pending'", (conv["id"],))
            c.execute("INSERT INTO pending_actions(id, conversation_id, created_at, tool, args, summary) VALUES (?,?,?,?,?,?)",
                      (aid, conv["id"], time.time(), name, p.model_dump_json(), summary))
        ui["action"] = {"id": aid, "summary": summary}
        log.info("proposed %s", name)
        return {"status": "awaiting_customer_confirmation", "summary": summary,
                "message": "Nothing changed yet. Tell the customer to check the card and press «تأكيد»."}

    def confirm(self, cid: str, action_id: str, accept: bool):
        from .agent import Result   # local import: agent imports this module
        conv = self._load(cid)
        with self.store.db() as c:
            a = c.execute("SELECT * FROM pending_actions WHERE id=? AND conversation_id=?", (action_id, cid)).fetchone()
        if not a or a["status"] != "pending":
            return Result("هذا الطلب منتهي أو تم تنفيذه.")
        if time.time() - a["created_at"] > EXPIRES_MINUTES * 60:
            self._close_action(action_id, "expired")
            return Result("انتهت صلاحية الطلب. اطلبه مرة ثانية لو سمحت.")
        if not accept:
            self._close_action(action_id, "declined")
            self._note(cid, f"The customer pressed «إلغاء»: the proposed change ({a['tool']}) was NOT made.")
            log.info("declined %s", a["tool"])
            return Result("تمام، ما غيرت شي. تبي شي ثاني؟")
        tool = TOOLS[a["tool"]]
        ctx = self._ctx(conv)
        p = tool.params.model_validate_json(a["args"])
        try:
            with self.store.tx() as c:
                if c.execute("UPDATE pending_actions SET status='running' WHERE id=? AND status='pending'", (action_id,)).rowcount != 1:
                    return Result("هذا الطلب تم تنفيذه.")
                out = tool.execute(c, ctx, p)
                c.execute("UPDATE pending_actions SET status='done', result=? WHERE id=?",
                          (json.dumps(out, ensure_ascii=False), action_id))
                self.store.audit(c, "customer", "confirmed:" + a["tool"], cid, {"action": action_id})
        except ToolError as e:
            self._close_action(action_id, "failed")
            self._note(cid, f"The customer confirmed but the change failed: {e.code}.")
            log.info("confirm failed: %s", e.code)
            return Result(refused(e.code, hours=self.config.policy("change_min_hours")))   # English: Assistant._localize
        self._note(cid, f"The customer pressed «تأكيد». Done: {compact(out)}")
        msg = done_message(a["tool"], out)
        self._log(cid, "assistant", msg, {"path": "confirm", "tool": a["tool"]})
        log.info("executed %s", a["tool"])
        return Result(msg, {"done": a["tool"]})

    def _close_action(self, action_id: str, status: str):
        with self.store.db() as c:
            c.execute("UPDATE pending_actions SET status=? WHERE id=? AND status='pending'", (status, action_id))


def done_message(tool: str, out: dict) -> str:
    """The confirmation the customer reads is written by code from the database result, never by the model."""
    if out.get("done_text"):   # tools that write their own confirmation (clinic_tools/intake_tools.py)
        return out["done_text"]
    if tool == "book_appointment":
        return (f"تم حجز موعدك ✅ {out['day']} مع {out['doctor']} في {out['branch']}. رقم الموعد {out['appointment_id']}."
                + arrive_text(out.get("arrive_early")))   # policies.arrive_early_minutes
    if tool == "cancel_appointment":
        return f"تم إلغاء الموعد ✅ ({out['day']})."
    return f"تم تغيير الموعد ✅ الموعد الجديد {out['day']} مع {out['doctor']} في {out['branch']}."
