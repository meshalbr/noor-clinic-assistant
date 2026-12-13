"""Running the model's tool calls (mixed into Assistant, ai/agent.py). Every call is checked in code: a repeated call is
not run again, a tool the conversation may not use is refused, only one change may wait for Confirm, and every
refusal goes back to the model as {"error": ..., "message": ...} that says what to do next."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from ..clinic_tools.tools import TOOLS, Ctx, ToolError, compact
from ..core import logs
from . import handoff

log = logs.get("agent")


@dataclass
class Calls:
    """The tool calls of one customer message (Assistant._loop)."""
    used: list[str] = field(default_factory=list)          # names, in order
    slot_counts: list[int] = field(default_factory=list)   # how many free slots each search_slots call found
    seen: set[str] = field(default_factory=set)            # name + arguments of every call
    proposed: bool = False                                 # a change already waits for Confirm
    answer_now: bool = False                               # after a repeated call the model gets no tools: it must answer


class DispatchMixin:
    """Uses self.send_code (identity.py), self.propose (actions.py)."""

    def _run_calls(self, conv: dict, ctx: Ctx, turn, tool_names: list[str], ui: dict, history: list, evidence: list,
                   calls: Calls) -> None:
        """One model turn's tool calls: run (or refuse) each, its result added to the history and to the evidence the
        reply checks use."""
        history.append({"role": "assistant", "content": turn.content or None, "tool_calls": [
            {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments if isinstance(
                c.arguments, str) else json.dumps(c.arguments, ensure_ascii=False)}} for c in turn.tool_calls]})
        for call in turn.tool_calls:
            calls.used.append(call.name)
            sig = call.name + "|" + (call.arguments if isinstance(call.arguments, str) else json.dumps(call.arguments, sort_keys=True, ensure_ascii=False))
            if sig in calls.seen:
                # Seen live: a fallback model called search_help three times with the same query, used up the
                # day's quota and the customer got "busy". A repeat is not run again.
                out = {"error": "repeated_call", "message": "You already have this result above. Answer the customer now."}
                calls.answer_now = True
                log.warning("repeated tool call not run again: %s", call.name)
            elif call.name not in tool_names:
                out = {"error": "unknown_tool"}
            elif TOOLS[call.name].writes and calls.proposed:
                out = {"error": "one_change_at_a_time", "message": "Only one change can wait for confirmation."}
            else:
                out = self._dispatch(conv, ctx, call.name, call.arguments, ui)
                calls.proposed = calls.proposed or out.get("status") == "awaiting_customer_confirmation"
                if call.name == "search_slots" and "slots" in out:
                    calls.slot_counts.append(len(out["slots"]))
            calls.seen.add(sig)
            content = compact(out)
            evidence.append(content)
            history.append({"role": "tool", "tool_call_id": call.id, "name": call.name, "content": content})

    def _dispatch(self, conv: dict, ctx: Ctx, name: str, args, ui: dict) -> dict:
        """Run one tool call. Every refusal comes back to the model as {"error": ..., "message": ...}."""
        tool = TOOLS[name]
        if isinstance(args, str):
            try:
                args = json.loads(args or "{}")
            except json.JSONDecodeError:
                return {"error": "invalid_json"}
        try:
            p = tool.params.model_validate(args or {})
        except Exception as e:  # pydantic validation error
            return {"error": "invalid_arguments", "message": str(e)[:200]}
        try:
            if name == "start_verification":
                return self.send_code(conv, p.national_id, ui)
            if name == "transfer_to_human":
                return handoff.transfer(self, conv, ctx, p, ui)
            if tool.writes:
                return self.propose(conv, ctx, name, p, ui)
            out = tool.run(ctx, p)
            doctors = out.pop("_doctors", None) if name == "search_slots" else None   # for the screen and the call only
            if name == "search_slots" and out.get("slots"):
                ui["slots"] = [{k: s[k] for k in ("slot_id", "day", "doctor", "branch", "title") if k in s} for s in out["slots"]]
                ui["doctors"], ui["slot_search"] = doctors, p.model_dump(mode="json", exclude_none=True)
            return out
        except ToolError as e:
            log.info("tool %s refused: %s", name, e.code)
            return {"error": e.code, "message": e.message}
