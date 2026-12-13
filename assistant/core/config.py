"""Settings: loads config/clinic.yaml and builds the clinic's public fact articles."""

from __future__ import annotations

import copy
import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]   # the project folder (clinic-assistant/)

# The privacy notice (Saudi PDPL) every new clinic shows (tenants.create_clinic writes it into its clinic.yaml): what is
# collected, why, how long, and exactly what the AI provider receives (REVIEW-2 N1-2): the text of the chat, and after
# verification the patient's name, the names and birth dates of the family on the file, the appointments and the visit
# reason (ai/identity.py verification note, clinic_tools/booking.py my_family / my_appointments). Never the ID or the
# code (ai/intake.py takes them out); a mobile typed in the chat is masked too. {days} becomes
# limits.keep_conversations_days. The owner may rewrite it, never empty it: an empty notice is on the missing-facts
# checklist and blocks going live (tenants.go_live). DEFAULTS keep "" (a file without the section behaves as before).
PRIVACY_NOTICE = ("🔒 خصوصيتك: نجمع اسمك ورقم هويتك وجوالك وتاريخ ميلادك فقط لحجز مواعيدك وإدارة ملفك، حسب نظام حماية "
                  "البيانات الشخصية. يرد عليك مساعد ذكاء اصطناعي عن طريق مزود تقنية قد يكون خارج المملكة: يوصله نص رسائلك، "
                  "وبعد التحقق من هويتك اسمك وأسماء أفراد عائلتك المسجلين معك وتواريخ ميلادهم ومواعيدك وسبب الزيارة. رقم "
                  "الهوية ورمز التحقق ما يوصلونه أبداً، ورقم الجوال نخفيه من رسائلك قبل ما توصله. نحذف المحادثات بعد {days} "
                  "يوم، ولك تطلب من العيادة الاطلاع على بياناتك أو تصحيحها أو حذفها.")
PRIVACY_NOTICE_EN = ("🔒 Your privacy: we collect only your name, ID number, mobile and birth date, to book and manage your "
                     "appointments, under the Saudi Personal Data Protection Law. Replies come from an AI assistant run by a "
                     "technology provider that may be outside the Kingdom: it receives the text of your messages and, once "
                     "you are verified, your name, the names and birth dates of the family members on your file, your "
                     "appointments and the reason for the visit. It never receives your ID number or the verification code, "
                     "and mobile numbers are masked in your messages before they reach it. Chats are deleted after {days} "
                     "days; you can ask the clinic to see, correct or delete your data.")
# The first default (before REVIEW-2 N1-2) understated what the provider receives. A clinic still showing it word for
# word gets today's text when its settings load; a notice the owner rewrote is never touched.
_OLD_NOTICES = {
    "notice": "🔒 خصوصيتك: نجمع اسمك ورقم هويتك وجوالك وتاريخ ميلادك فقط لحجز مواعيدك وإدارة ملفك، حسب نظام حماية البيانات "
              "الشخصية. يرد عليك مساعد ذكاء اصطناعي عن طريق مزود خدمة تقنية: رقم هويتك ما يوصله أبداً، والاسم وتاريخ الميلاد "
              "والجوال يوصلونه فقط إذا فتحت ملف جديد. نحذف المحادثات بعد {days} يوم، ولك تطلب من العيادة الاطلاع على "
              "بياناتك أو تصحيحها أو حذفها.",
    "notice_en": "🔒 Your privacy: we collect only your name, ID number, mobile and birth date, to book and manage your "
                 "appointments, under the Saudi Personal Data Protection Law. Replies come from an AI assistant run by a "
                 "technology provider: it never receives your ID number, and receives your name, birth date and mobile only "
                 "if you open a new file. Chats are deleted after {days} days; you can ask the clinic to see, correct or "
                 "delete your data."}
# Said wherever real patient files would enter a clinic still in demo mode (CSV import, staff add, chat registration).
DEMO_REFUSAL = ("أوقف وضع التجربة أولاً: في وضع التجربة يظهر رمز التحقق على الشاشة، فما ينفع تدخل ملفات مراجعين حقيقيين. "
                "شغّل python -m assistant.cli go-live (README: «Setting up a new clinic»، الخطوة 8).")

# Every setting a clinic file may leave out, with today's behaviour as its value (documented in config/clinic.yaml).
# Merged UNDER each clinic file, so a clinic made from an older template never misses a key.
DEFAULTS = {
    "clinic": {"moh_line": "937", "has_emergency_dept": False},
    "policies": {"change_min_hours": 24, "late_cancel": "handoff", "min_lead_minutes": 0, "booking_horizon_days": 21,
                 "one_active_per_specialty": True, "multi_visit_specialties": [], "age_limits": {"pediatrics": {"max": 13}},
                 "arrive_early_minutes": 15, "no_show_limit": 0, "dependant_max_age": 17},
    "identity": {"accepted_ids": ["national", "iqama"], "id_hint": "رقم الهوية أو الإقامة 10 أرقام"},
    "registration": {"mode": "staff", "notice": ""},
    "privacy": {"notice": "", "notice_en": ""},   # notice_en: for English chats (none: the Arabic notice)
    "security": {"registrations_per_hour": 5},   # register_patient attempts per WhatsApp number or web IP (ai/intake.py)
    "safety": {"emergency_extra": [], "not_emergency": []},
    "requests": {},
    "reports": {"open_from": "09:00", "open_to": "21:00", "closed_days": ["fri"]},
}


def merged(defaults: dict, given: dict) -> dict:
    """`given` over `defaults`, dict inside dict; a value or list in `given` replaces the default. Keeps `given`'s order."""
    out = {k: merged(defaults[k], v) if isinstance(v, dict) and isinstance(defaults.get(k), dict) else v
           for k, v in given.items()}
    for k, v in defaults.items():
        out.setdefault(k, copy.deepcopy(v))
    return out


@dataclass
class Config:
    raw: dict
    path: Path
    secrets: dict = field(default_factory=dict)   # this clinic's own keys (tenants/<slug>/.env), never in os.environ

    def __getitem__(self, key):
        return self.raw[key]

    def secret(self, name: str, default: str = "") -> str:
        """A key for THIS clinic: its own .env first (several clinics on one server), then the server's shared .env."""
        return self.secrets.get(name) or os.environ.get(name, default)

    def own_secret(self, name: str) -> str:
        """A key that says WHICH number or channel is this clinic's (WHATSAPP_ENABLED, WHATSAPP_PHONE_NUMBER_ID,
        PHONE_ENABLED): a clinic folder reads it from its own .env only, never from the server's shared .env, so on one
        server process (README "Going live") the demo clinic's test number never becomes every clinic's number."""
        return self.secrets.get(name, "") if self.path.parent.parent.name == "tenants" else self.secret(name)

    @property
    def slug(self) -> str:
        """Short name of the clinic (its folder under tenants/), or "default" for the single-clinic setup."""
        return self.raw.get("slug") or (self.path.parent.name if self.path.parent.parent.name == "tenants" else "default")

    @property
    def clinic(self) -> dict:
        return self.raw["clinic"]

    @property
    def limits(self) -> dict:
        return self.raw["limits"]

    @property
    def security(self) -> dict:
        return self.raw["security"]

    @property
    def fictional(self) -> bool:
        """The demo's made-up clinic (seeded patients and doctors): security.demo_data, by default the same as demo_mode."""
        return bool(self.security.get("demo_data", self.security["demo_mode"]))

    def demo_refusal(self) -> str | None:
        """The go-live guard: while demo_mode is on (codes on screen) no real patient file may come in. Returns the
        reason to show, or None when real files are allowed."""
        return DEMO_REFUSAL if self.security.get("demo_mode") else None

    def privacy_notice(self, lang: str = "ar") -> str:
        """The notice in the patient's language ("" when the clinic has none: then no language has one)."""
        notice = self.raw["privacy"].get("notice") or ""
        return (self.raw["privacy"].get("notice_en") or notice) if notice and lang == "en" else notice

    def policy(self, key: str):
        """One clinic rule (policies: in clinic.yaml), e.g. cfg.policy("change_min_hours") -> 24."""
        return self.raw["policies"][key]

    def articles(self) -> list[dict]:
        """Every fact the assistant may state about the clinic, as short searchable articles (all public)."""
        from . import facts   # the shared wording of the facts (also the quick buttons)
        c = self.clinic
        arts = [
            {"id": "hours", "title": "ساعات العمل والدوام", "text": c["hours"],
             "keywords": "مواعيد العمل أوقات الدوام متى تفتحون تقفلون فاتحين مفتوح مغلق الجمعة السبت الويكند الليل "
                         "opening hours working hours open close closed time friday weekend"},
            {"id": "branches", "title": "الفروع والمواقع والعنوان",
             "text": f"{c['name']} في {c['city']}. " + facts.branches_text(c),   # with each branch's map link and phone
             "keywords": "وين موقعكم مكانكم الموقع العنوان فرع فروع خريطة لوكيشن ارسل الموقع location address where branch branches map"},
            *facts.insurance_articles(c),                                        # the summary, then one per listed company
            {"id": "prices", "title": "الأسعار ورسوم الكشف", "text": facts.price_text(c),
             "keywords": "سعر أسعار كم بكم تكلفة رسوم الكشف المراجعة price prices cost fee how much"},
            {"id": "contact", "title": "التواصل ورقم الهاتف",
             "text": f"هاتف {c['name']}: {c['phone']}.",
             "keywords": "رقم تلفون هاتف جوال اتصال تواصل phone number call contact"},
        ]
        for i, rule in enumerate(c.get("rules", []), 1):
            arts.append({"id": f"rule{i}", "title": "تعليمات المراجعين", "text": rule})
        if self.privacy_notice():   # «وش تسوون ببياناتي؟» is answered from the notice (and the checklist sees it is set)
            arts.append({"id": "privacy", "title": "خصوصية البيانات وحماية المعلومات الشخصية", "text": self.privacy_notice(),
                         "keywords": "خصوصية الخصوصية بياناتي معلوماتي حماية البيانات وش تسوون ببياناتي تحذفون الذكاء "
                                     "الاصطناعي privacy personal data delete my data ai"})
        return arts

    def doctors_article(self, store) -> dict:
        """The clinic's specialties and doctors (branch, title, days, fee), built from the booking database."""
        from ..clinic_tools.doctors import doctors_article
        return doctors_article(self, store)

    def facts_hash(self) -> str:
        """Changes whenever a fact changes, so cached answers are thrown away automatically."""
        return hashlib.sha256(json.dumps(self.raw["clinic"], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def load_config(path: str | os.PathLike | None = None) -> Config:
    p = Path(path or os.environ.get("CLINIC_CONFIG", ROOT / "config" / "clinic.yaml"))
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    for section in ("clinic", "brand", "llm", "limits", "security"):
        if section not in raw:
            raise ValueError(f"{p}: missing section '{section}'")
    raw = merged(DEFAULTS, raw)
    for key, new in (("notice", PRIVACY_NOTICE), ("notice_en", PRIVACY_NOTICE_EN)):
        if " ".join(str(raw["privacy"].get(key) or "").split()) == _OLD_NOTICES[key]:
            raw["privacy"][key] = new   # the old default text, unchanged by the owner (_OLD_NOTICES)
    for key in ("notice", "notice_en"):
        raw["privacy"][key] = str(raw["privacy"].get(key) or "").replace("{days}", str(raw["limits"].get("keep_conversations_days", 30)))
    # a clinic folder (tenants/<slug>/) keeps its own keys next to its settings; they stay out of os.environ so one
    # clinic can never use another clinic's WhatsApp token or SMS key
    secrets = read_env_file(p.parent / ".env") if p.parent.parent.name == "tenants" else {}
    return Config(raw, p, secrets)


def read_env_file(path: Path) -> dict:
    """KEY=value lines as a dict (values are never printed)."""
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def load_env_file(path: Path) -> None:
    """KEY=value lines into os.environ (only keys not already set). Values are never printed."""
    for k, v in read_env_file(path).items():
        os.environ.setdefault(k, v)
