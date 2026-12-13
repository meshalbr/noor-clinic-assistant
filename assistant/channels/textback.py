"""The missed-call text-back (channels/phone.py CallEngine.send_textback): after a call that ended without a booking,
or a call the clinic's own phone missed, the caller gets one WhatsApp message to continue there."""

from __future__ import annotations

from typing import Callable

from .sms import international


def whatsapp_textback(cfg, wa, tests: set[str]) -> Callable[[str, str], bool] | None:
    """The missed-call message: an APPROVED WhatsApp utility template (channels.phone.textback_template, {{1}} = the
    clinic's name, e.g. «شكراً لاتصالك بـ{{1}}، فاتنا اتصالك. تقدر تحجز أو تسأل هنا مباشرة.»). Business-started
    messages need a template; the patient's reply opens the normal WhatsApp conversation with the assistant.
    Demo mode: only the owner's test numbers ever get it (the demo patients' numbers are made up)."""
    pc = (cfg.raw.get("channels") or {}).get("phone") or {}
    template = cfg.secret("WHATSAPP_TEXTBACK_TEMPLATE") or pc.get("textback_template") or ""
    if not template:
        return None
    wa_cfg = (cfg.raw.get("channels") or {}).get("whatsapp") or {}

    def send(caller: str, lang: str) -> bool:
        if not wa.enabled:
            return False
        if cfg.security["demo_mode"] and international(caller) not in tests:
            return False
        body = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": international(caller), "type": "template",
                "template": {"name": template, "language": {"code": "en" if lang == "en" else wa_cfg.get("template_language", "ar")},
                             "components": [{"type": "body", "parameters": [{"type": "text", "text": cfg.clinic["name"]}]}]}}
        return wa.send(body) is not False
    return send
