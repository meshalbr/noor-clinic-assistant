"""SMS: sends the one-time code (ai/identity.py), and reminders WhatsApp could not send, through the clinic's SMS provider.

Providers (config/clinic.yaml `sms.provider`; secrets in .env):
    taqnyat    Saudi. POST https://api.taqnyat.sa/v1/messages, Bearer token, JSON {recipients, body, sender}   TAQNYAT_TOKEN
    unifonic   Saudi. POST https://el.cloud.unifonic.com/rest/SMS/messages, form {AppSid, SenderID, Recipient, Body}   UNIFONIC_APPSID
    twilio     international, handy for a first test. POST .../Accounts/{sid}/Messages.json, Basic auth   TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN
In Saudi Arabia the sender name (e.g. "AlWaha") must be registered with the provider; that needs the business's CR.

Safety:
    - demo_mode: SMS go ONLY to the numbers in SMS_TEST_NUMBERS (.env: your own phone). The demo patients have made-up
      numbers that may belong to real people; they get nothing, and the demo shows their code on screen as before.
    - the code is never logged and never shown to the model; logs keep only the last 2 digits of the phone.
    - returns True only when the provider accepted the message; identity.py tells the patient honestly otherwise.
"""

from __future__ import annotations

import base64

import httpx

from ..core import logs
from ..core.text import fold_digits

log = logs.get("sms")
PROVIDERS = ("taqnyat", "unifonic", "twilio")


def international(phone: str) -> str:
    """05XXXXXXXX / +9665XXXXXXXX / 009665XXXXXXXX -> 9665XXXXXXXX."""
    d = "".join(ch for ch in fold_digits(phone or "") if ch.isdigit())
    if d.startswith("00"):
        d = d[2:]
    return "966" + d[1:] if d.startswith("05") and len(d) == 10 else d


def test_numbers(cfg) -> set[str]:
    """The owner's own phones (.env CODE_TEST_NUMBERS, or SMS_TEST_NUMBERS): the only numbers messaged in demo mode."""
    raw = cfg.secret("CODE_TEST_NUMBERS") or cfg.secret("SMS_TEST_NUMBERS")
    return {international(n) for n in raw.replace(";", ",").split(",") if n.strip()}


def code_text(clinic: str, code: str, minutes: int) -> str:
    return f"رمز التحقق لدى {clinic}: {code}\nلا تشاركه مع أحد. صالح {minutes} دقائق."


class Sms:
    def __init__(self, cfg, transport: httpx.BaseTransport | None = None):
        s = cfg.raw.get("sms") or {}
        self.cfg = cfg
        self.provider = (cfg.secret("SMS_PROVIDER") or s.get("provider") or "").strip().lower()
        self.sender = (cfg.secret("SMS_SENDER") or s.get("sender") or "").strip()
        self.demo = bool(cfg.security["demo_mode"])
        self.test_numbers = test_numbers(cfg)
        self.clinic, self.minutes = cfg.clinic["name"], cfg.security["otp_minutes"]
        self.http = httpx.Client(timeout=15, transport=transport)
        if self.provider and self.provider not in PROVIDERS:
            log.error("unknown sms.provider %r (use one of %s)", self.provider, ", ".join(PROVIDERS))
            self.provider = ""

    @property
    def ready(self) -> bool:
        need = {"taqnyat": ["TAQNYAT_TOKEN"], "unifonic": ["UNIFONIC_APPSID"], "twilio": ["TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN"]}
        return bool(self.provider and self.sender and all(self.cfg.secret(k) for k in need.get(self.provider, ["-"])))

    def allowed(self, phone: str) -> bool:
        """In demo mode only the test numbers may receive a real SMS."""
        return (not self.demo) or international(phone) in self.test_numbers

    def send_code(self, phone: str, code: str) -> bool:
        if not self.ready or not self.allowed(phone):
            return False
        return self.send(phone, code_text(self.clinic, code, self.minutes))

    def send_text(self, phone: str, text: str) -> bool:
        """Any other short message to a patient (reminders.py, when WhatsApp cannot send). Same rules as the code:
        nothing without a ready provider, and in demo mode only to the test numbers."""
        if not self.ready or not self.allowed(phone):
            return False
        return self.send(phone, text)

    def send(self, phone: str, text: str) -> bool:
        to = international(phone)
        try:
            ok = getattr(self, "_" + self.provider)(to, text)
        except httpx.HTTPError as e:
            log.warning("sms via %s to …%s failed: %s", self.provider, to[-2:], type(e).__name__)
            return False
        log.info("sms via %s to …%s: %s", self.provider, to[-2:], "accepted" if ok else "refused")
        return ok

    # -- providers: each returns True when the provider accepted the message -------------------------------------
    def _taqnyat(self, to: str, text: str) -> bool:
        r = self.http.post("https://api.taqnyat.sa/v1/messages", headers={"Authorization": "Bearer " + self.cfg.secret("TAQNYAT_TOKEN")},
                           json={"recipients": [to], "body": text, "sender": self.sender})
        if r.status_code not in (200, 201):
            log.warning("taqnyat answered HTTP %s", r.status_code)
            return False
        return True

    def _unifonic(self, to: str, text: str) -> bool:
        r = self.http.post("https://el.cloud.unifonic.com/rest/SMS/messages",
                           data={"AppSid": self.cfg.secret("UNIFONIC_APPSID"), "SenderID": self.sender, "Recipient": to, "Body": text})
        try:
            ok = r.status_code == 200 and str(r.json().get("success")).lower() == "true"
        except ValueError:
            ok = False
        if not ok:
            log.warning("unifonic answered HTTP %s", r.status_code)
        return ok

    def _twilio(self, to: str, text: str) -> bool:
        sid, token = self.cfg.secret("TWILIO_ACCOUNT_SID"), self.cfg.secret("TWILIO_AUTH_TOKEN")
        auth = base64.b64encode(f"{sid}:{token}".encode()).decode()
        r = self.http.post(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json", headers={"Authorization": "Basic " + auth},
                           data={"To": "+" + to, "From": self.sender, "Body": text})
        if r.status_code not in (200, 201):
            log.warning("twilio answered HTTP %s", r.status_code)
            return False
        return True
