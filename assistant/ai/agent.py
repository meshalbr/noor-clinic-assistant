"""The assistant: one message in, one safe reply out.

Order of work for each customer message (cheapest first):
  0. a hard emergency gets the 997 answer before anything else: staff hold, kill switch, limits   (_urgent)
  1. fixed checks: kill switch, limits, emergency, off-topic          -> answered by code, 0 tokens   (_answer)
  2. answer cache for repeated general questions                     -> 0 tokens                     (_answer)
  3. the model, with tools; every tool call is checked in code       -> ai/llm.py, clinic_tools/      (_loop, _dispatch)
  4. changes become a pending action; only Confirm executes it       -> ai/actions.py
  5. the reply passes the output checks; one retry, then fixed text  -> ai/safety.py                  (_loop)
  6. the log keeps masked text only (IDs and phone numbers hidden)   -> core/text.mask_personal       (_log, _save_history)

Identity (one-time code) lives in ai/identity.py, the Confirm button in ai/actions.py, prompts in ai/prompts.py; the
reply checks in ai/checks.py, the answer cache in ai/cache.py, conversation records in ai/records.py, and the state
line and documents the model is given each message in ai/state.py, running the tool calls in ai/dispatch.py.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field

from .. import ops
from ..channels import outbox
from . import checks, emergency, handoff, i18n, prompts, safety
from ..clinic_tools import search
from ..clinic_tools.tools import CUSTOMER_TOOLS, PUBLIC_TOOLS, STAFF_TOOLS, TOOLS, Ctx
from ..core import logs
from ..core.store import Store, now_riyadh
from ..core.text import clean_input, mask_personal
from ..knowledge.library import ROLE_LABELS
from .actions import ActionsMixin
from .dispatch import Calls, DispatchMixin
from .cache import CacheMixin
from .identity import IdentityMixin
from .llm import LLM, LLMError
from .records import RecordsMixin
from .state import StateMixin

log = logs.get("agent")
RELEASED = ("Staff took over this conversation earlier but have not answered for a while; their request is still open. You "
            "answer the customer again from now on; do not repeat what staff already said.")


@dataclass
class Result:
    reply: str
    ui: dict = field(default_factory=dict)       # cards for the screen: slots, verify, action, handoff, emergency
    sources: list = field(default_factory=list)  # document titles used
    meta: dict = field(default_factory=dict)     # for the log only: path, tools, tokens, blocked, ms

    def as_dict(self) -> dict:
        return {"reply": self.reply, "ui": self.ui, "sources": self.sources}


class Assistant(RecordsMixin, StateMixin, CacheMixin, DispatchMixin, IdentityMixin, ActionsMixin):
    def __init__(self, config, store: Store, library, llm: LLM):
        self.config, self.store, self.library, self.llm = config, store, library, llm
        self.limits, self.sec = config.limits, config.security
        outbox.ensure(store)   # the staff_outbox table and handoffs.patient_wrote_at
        self.refresh()

    def refresh(self) -> None:
        """(Re)build everything made from the clinic's facts. Called at start and after the owner edits them."""
        config = self.config
        self.clinic = config.clinic
        self.branch_names = {b["id"]: b["name"] for b in self.clinic["branches"]}
        self.tool_schemas = {n: TOOLS[n].schema() for n in TOOLS}
        for n in ("search_slots", "list_doctors", "join_waitlist"):   # this clinic's specialties, its own ones included
            self.tool_schemas[n]["function"]["parameters"]["properties"]["specialty"] = search.specialty_schema(config)
        self.canary = "K-" + hashlib.sha256((config.facts_hash() + "canary").encode()).hexdigest()[:10]
        self.customer_prompt = prompts.CUSTOMER.format(assistant=config["brand"]["assistant_name"], clinic=self.clinic["name"],
                                                       city=self.clinic["city"], canary=self.canary)
        self.facts_text = json.dumps(self.clinic, ensure_ascii=False) + "\n" + self.service_facts()

    # ================================================================================== customer messages
    def message(self, cid: str, text: str) -> Result:
        conv = self._load(cid)
        text = clean_input(text)
        if not text:
            return Result("اكتب رسالتك لو سمحت.")
        t0 = time.monotonic()
        self._log(cid, "user", text)
        lang = i18n.language_of(text)
        if lang and lang != conv.get("lang"):   # the patient switched language: the conversation follows
            with self.store.db() as c:
                c.execute("UPDATE conversations SET lang=? WHERE id=?", (lang, cid))
            conv["lang"] = lang
        held = conv.get("status") == "staff"   # a staff member holds it: kept for them, no model call (_held)
        res = self._held(conv, text) if held else None
        if res is None:
            if held:
                conv = self._load(cid)   # given back to the assistant: its note is in the history now
            res = handoff.finish(self.store, conv, self._localize(conv, self._answer(conv, text)))
        elif res.reply:
            res = self._localize(conv, res)
        res.meta["ms"] = int((time.monotonic() - t0) * 1000)
        if res.reply:
            self._log(cid, "assistant", res.reply, res.meta)
        with self.store.db() as c:
            c.execute("UPDATE conversations SET seen_at=?, user_messages=user_messages+1 WHERE id=?", (time.time(), cid))
        log.info("reply path=%s tools=%s blocked=%s ms=%s", res.meta.get("path"), res.meta.get("tools"),
                 res.meta.get("blocked"), res.meta["ms"])
        return res

    def _urgent(self, text: str) -> Result | None:
        """A hard red flag (ai/emergency.py) gets the fixed 997 answer, whatever state the conversation is in."""
        rules = self.config["safety"] or {}
        level, phrase = emergency.classify(text[:4000], rules.get("emergency_extra") or (), rules.get("not_emergency") or ())
        if level != "hard":
            return None
        self.store.bump_usage(fast_answers=1)
        return Result(safety.emergency_text(self.clinic, i18n.language_of(text) or "ar"), {"emergency": True},
                      meta={"path": "emergency", "phrase": phrase})

    def _held(self, conv: dict, text: str) -> Result | None:
        """Staff hold the conversation (api/inbox.py): the message is kept for them, no model call, no bot reply, and the
        inbox shows it on top. An emergency still gets 997 at once; staff are alerted and the request is marked «طارئ».
        None: staff left it unanswered for inbox.release_after_hours, so the assistant answers again."""
        cid = conv["id"]
        urgent = self._urgent(text)
        if urgent:
            outbox.patient_wrote(self.store, cid, emergency=True)
            ops.raise_alert(self.store, "emergency_while_held", cid[:8], clinic=self.clinic.get("name", ""))
            urgent.ui["with_staff"], urgent.meta["path"] = True, "emergency_held"
            return urgent
        if outbox.release_if_due(self.store, cid, float((self.config.raw.get("inbox") or {}).get("release_after_hours", 24) or 0)):
            self._note(cid, RELEASED)
            return None
        outbox.patient_wrote(self.store, cid)
        return Result("", {"with_staff": True}, meta={"path": "staff"})

    def _localize(self, conv: dict, res: Result) -> Result:
        """English conversations: the code's fixed replies in English (the model already answers in English)."""
        if conv.get("lang") == "en":
            res.reply = i18n.to_en(res.reply)
            for s in res.ui.get("slots") or []:
                s["day_en"] = i18n.day_en(s["day"])
            if res.ui.get("action"):
                res.ui["action"]["summary"] = i18n.summary_en(res.ui["action"]["summary"], search.specialties_en(self.config))
        return res

    def confirm(self, cid: str, action_id: str, accept: bool) -> Result:
        return self._localize({"lang": self._lang(cid)}, ActionsMixin.confirm(self, cid, action_id, accept))

    def verify(self, cid: str, code: str) -> dict:
        r = IdentityMixin.verify(self, cid, code)
        if "message" in r and self._lang(cid) == "en":
            r["message"] = i18n.to_en(r["message"])
        return r

    def _answer(self, conv: dict, text: str) -> Result:
        cid = conv["id"]
        # 0. an emergency before the kill switch and the limits (the soft path's second pass is already checked)
        urgent = None if conv.get("_gated") else self._urgent(text)
        if urgent:
            if self.store.setting("bot_enabled", "1") != "1":
                self._handoff(cid, "طارئ: المساعد موقوف، ووصل المراجع رقم الإسعاف. تواصلوا معه")
            return urgent
        # 1. fixed checks (0 tokens)
        if self.store.setting("bot_enabled", "1") != "1":
            self._handoff(cid, "المساعد موقوف من لوحة التحكم: رسالة العميل تحتاج رد موظف")
            return Result("حياك الله، فريق خدمة العملاء بيرد عليك بأقرب وقت.", {"handoff": True}, meta={"path": "paused"})
        if conv["user_messages"] >= self.limits["messages_per_conversation"]:
            return Result(f"وصلنا الحد الأعلى لهالمحادثة. تقدر تتصل على {self.clinic['phone']} أو تبدأ محادثة جديدة.",
                          meta={"path": "limit"})
        gate, tried = (None, False) if conv.get("_gated") else safety.before(text, self.clinic, self.limits["message_chars"], self.config["safety"])
        if tried:
            with self.store.db() as c:
                self.store.audit(c, "customer", "rule_change_attempt", cid, {"text": mask_personal(text)[:200]})
        if gate and gate.kind == "emergency_soft":   # the 997 card, and the patient is still helped (e.g. a booking)
            res = self._answer({**conv, "_gated": True}, f"{text}\n\n({gate.reply})")   # the note travels with the message
            res.ui["emergency"], res.meta["emergency"] = True, "soft"
            return res
        if gate:
            self.store.bump_usage(fast_answers=1)
            return Result(gate.reply, {"emergency": True} if gate.kind == "emergency" else {}, meta={"path": gate.kind})
        # 2. answer cache (0 tokens)
        key = self._cache_key(conv, text)
        if key:
            hit = self._cache_get(key)
            if hit:
                self.store.bump_usage(cache_hits=1)
                return Result(hit, meta={"path": "cache"})
        calls_today = self.store.usage_today().get("llm_calls", 0)
        if calls_today >= 0.8 * self.limits["llm_calls_per_day"]:
            ops.raise_alert(self.store, "budget", f"{calls_today}/{self.limits['llm_calls_per_day']}", clinic=self.clinic.get("name", ""))
        if calls_today >= self.limits["llm_calls_per_day"]:
            self._handoff(cid, "تجاوز الحد اليومي لاستخدام المساعد")
            return Result(f"المساعد مشغول اليوم. حولت طلبك لموظف، أو اتصل على {self.clinic['phone']}.", {"handoff": True},
                          meta={"path": "budget"})
        # 3. the model. Least privilege: before verification it does not even see the personal-file tools.
        text, early = self._intercept_id(conv, text)   # an ID never reaches the model: the server verifies (ai/intake.py)
        if early:
            return early
        history = json.loads(conv["history"]) + [{"role": "user", "content": text}]
        ctx = self._ctx(conv)
        tools = CUSTOMER_TOOLS if ctx.verified_patient_id else PUBLIC_TOOLS
        state = self._customer_state(conv, ctx) + self._facts_for(text, ctx.labels)
        try:
            res = self._loop(conv, ctx, history, self.customer_prompt, tools, state)
        except LLMError as e:
            self.store.bump_usage(fallbacks=1)
            self._handoff(cid, "المساعد ما قدر يتصل بالنموذج: " + mask_personal(text)[:150])
            with self.store.db() as c:
                self.store.audit(c, "system", "llm_down", cid, {"error": str(e)[:300]})
            ops.raise_alert(self.store, "model_down", str(e)[:200], clinic=self.clinic.get("name", ""))
            log.error("model unavailable: %s", e)
            return Result(f"النظام مشغول لحظات. حولت طلبك لموظف بيتواصل معك، أو اتصل على {self.clinic['phone']}.",
                          {"handoff": True}, meta={"path": "llm_down"})
        if key and res.meta.get("cacheable"):
            self._cache_put(key, res.reply)
        return res

    # ================================================================================== the model loop
    def _loop(self, conv, ctx: Ctx, history: list, prompt: str, tool_names: list[str], state: str) -> Result:
        tools = [self.tool_schemas[n] for n in tool_names]
        ui: dict = conv.pop("_ui", None) or {}   # a code box or card the server made before the model (ai/intake.py)
        evidence = [self.facts_text, state] + [m.get("content") or "" for m in history if m["role"] in ("user", "tool")]
        calls = Calls()
        with self.store.db() as c:    # a change the customer really confirmed earlier may be mentioned ("تم حجز موعدك")
            confirmed_before = bool(c.execute("SELECT 1 FROM pending_actions WHERE conversation_id=? AND status='done'",
                                              (conv["id"],)).fetchone())
        usage = {"in": 0, "out": 0, "cached": 0, "calls": 0}
        retried = False
        reply = blocked = None
        for _ in range(self.limits["tool_steps_per_message"]):
            msgs = [{"role": "system", "content": prompt}, {"role": "system", "content": state}] + self._window(history)
            t0 = time.monotonic()
            turn = self.llm.complete(msgs, [] if calls.answer_now else tools)
            usage["calls"] += 1
            for k in ("in", "out", "cached"):
                usage[k] += turn.usage.get(k, 0)
            log.info("model %s in=%s cached=%s out=%s ms=%d tools=%s", turn.model, turn.usage.get("in"), turn.usage.get("cached"),
                     turn.usage.get("out"), (time.monotonic() - t0) * 1000, [c.name for c in turn.tool_calls])
            if turn.usage.get("fallback"):
                self.store.bump_usage(fallbacks=1)
            if turn.invalid_call:
                history.append({"role": "system", "content": prompts.NOTE_INVALID_CALL.format(error=turn.invalid_call[:150])})
                continue
            if turn.tool_calls:
                self._run_calls(conv, ctx, turn, tool_names, ui, history, evidence, calls)
                continue
            note, reply, blocked = checks.review(turn.content or "", evidence, self.canary, self.clinic, self.config, conv, ui,
                                                 calls.slot_counts, confirmed_before, retried)
            if note:   # one retry with a note that says what was wrong
                retried = True
                history.append({"role": "system", "content": note})
                continue
            break
        if reply is None:
            reply, blocked = "خلني أحولك لموظف يكمل معك، لحظات.", "step_limit"
            self._handoff(conv["id"], "المساعد ما قدر يكمل الطلب")
            ui["handoff"] = True
        history.append({"role": "assistant", "content": reply})
        self._save_history(conv["id"], history, usage)
        self.store.bump_usage(llm_calls=usage["calls"], tokens_in=usage["in"], tokens_out=usage["out"],
                              cached_in=usage["cached"], blocked=int(bool(blocked)))
        if blocked:
            log.warning("reply held: %s", blocked)
            with self.store.db() as c:
                self.store.audit(c, "assistant", "reply_held", conv["id"], {"why": blocked})
        # Only answers that came from the clinic's documents are reused for other customers. Seen live: a one-off odd
        # refusal ("أهلاً بك، مع السلامة" + refusal, no tool used) was cached and repeated word for word to the next person.
        cacheable = not blocked and bool(calls.used) and set(calls.used) == {"search_help"} and bool(ctx.sources) and not ui
        return Result(reply, ui, list(ctx.sources), {"path": "model", "tools": calls.used, "blocked": blocked,
                                                    "tokens": usage, "cacheable": cacheable})

    def pick_slot(self, cid: str, slot_id: int) -> Result:
        """A tapped time (web card, WhatsApp row, Messenger button, phone key): the model gets the exact slot id in a
        note, so a booking never depends on it finding the id again in its history."""
        conv = self._load(cid)
        s = search.tapped_slot(self._ctx(conv), slot_id)
        if not s:
            return self._localize(conv, Result("للأسف الموعد انحجز قبل لحظات. أدور لك وقت ثاني؟", meta={"path": "slot_gone"}))
        self._note(cid, f"The customer tapped a free time: slot_id {s['id']} ({s['day']}, {s['doctor']}, {s['branch']}). "
                        "Use exactly this slot_id.")
        return self.message(cid, i18n.pick_slot(conv.get("lang") or "ar", s["day"], s["doctor"], s["branch"]))

    # ================================================================================== staff questions
    def staff_message(self, cid: str, username: str, role: str, text: str) -> Result:
        """Questions over the company's documents, limited to the labels of the staff member's role."""
        conv = self._load(cid, "staff")
        if conv["staff_user"] != username:
            raise KeyError("conversation")
        text = clean_input(text)[: self.limits["message_chars"]]
        if not text:
            return Result("اكتب سؤالك.")
        self._log(cid, "user", text)
        ctx = self._ctx(conv, ROLE_LABELS.get(role, {"public"}))
        prompt = prompts.STAFF.format(clinic=self.clinic["name"], role=role, canary=self.canary)
        history = json.loads(conv["history"]) + [{"role": "user", "content": text}]
        try:
            res = self._loop(conv, ctx, history, prompt, STAFF_TOOLS,
                             f"Now: {now_riyadh():%Y-%m-%d %H:%M}. Staff role: {role}." + self._facts_for(text, ctx.labels))
        except LLMError as e:
            log.error("model unavailable (staff): %s", e)
            res = Result("النموذج غير متاح الآن، حاول بعد دقيقة.")
        self._log(cid, "assistant", res.reply, res.meta)
        with self.store.db() as c:
            c.execute("UPDATE conversations SET seen_at=?, user_messages=user_messages+1 WHERE id=?", (time.time(), cid))
        return res
