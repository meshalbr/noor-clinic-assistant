"""How a one-time code reaches the patient's phone: one gate in front of every way of sending it.

Order (security.code_channels in clinic.yaml, default whatsapp then sms):
    whatsapp   WhatsApp authentication template to the phone ON THE FILE (about 0.04 SAR a message in KSA)
    sms        SMS through the clinic's provider (channels/sms.py), only if the clinic wants a backup
The first that accepts the message wins; if none can, identity.py shows the code on screen (demo) or hands to staff.

Rules kept here, for every channel:
    - for an existing file the code goes only to the phone registered on that file (identity.py passes that number; a
      number typed in the chat is never used for it), so knowing someone's ID is not enough
    - for a NEW file (register_patient, ai/intake.py) the code goes to the mobile the patient typed: that code is what
      proves the mobile before the file opens. An ID that already has a file gets the normal code to the phone on that
      file instead, so a typed number can never take over an existing file
    - demo mode: only the owner's test numbers (CODE_TEST_NUMBERS or SMS_TEST_NUMBERS in .env) get a real message;
      the demo patients' made-up numbers, which may belong to real people, never do
"""

from __future__ import annotations

from typing import Callable

from ..core import logs
from .sms import international

log = logs.get("codes")
Sender = Callable[[str, str], bool]


class CodeDelivery:
    def __init__(self, demo: bool, senders: list[tuple[str, Sender]], tests: set[str]):
        self.demo, self.senders, self.tests = demo, senders, tests

    @property
    def names(self) -> list[str]:
        return [n for n, _ in self.senders]

    def __call__(self, phone: str, code: str) -> bool:
        if self.demo and international(phone) not in self.tests:
            return False   # demo: never message a made-up number
        for name, send in self.senders:
            try:
                if send(phone, code):
                    log.info("code delivered by %s to …%s", name, international(phone)[-2:])
                    return True
            except Exception:
                log.exception("code delivery by %s raised", name)
            log.warning("code not delivered by %s, trying the next way", name)
        return False
