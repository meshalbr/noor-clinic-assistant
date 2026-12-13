"""Many clinics on one server, each fully separate.

    uvicorn assistant.api.platform:app --port 8790        (start.bat)

Every clinic is a folder:  tenants/<slug>/clinic.yaml   its facts, brand, rules, `hosts: [alwaha.noor.sa]`
                                          .env          its own keys (WhatsApp token, SMS key): never shared
                                          data/clinic.db its own database: patients, bookings, staff, documents
A request is sent to ONE clinic's app by the web address it came to (alwaha.noor.sa, or alwaha.localhost on this
laptop). Separate database files mean one clinic's patients, staff or salary files can never appear in another
clinic's answers, whatever a query forgets to filter. The demo clinic (config/clinic.yaml) answers on 127.0.0.1 and
localhost.

WhatsApp for all clinics through one Meta app (how Meta's Embedded Signup works for a Tech Provider): Meta calls
/api/whatsapp/webhook on the platform address; the platform checks Meta's signature with the platform app secret
(.env WHATSAPP_APP_SECRET) and hands each message to the clinic that owns the receiving number (phone_number_id).
A clinic with its own Meta app can instead use the webhook on its own address.

    python -m assistant.cli new-clinic <slug> "<clinic name>" <host>     creates a clinic folder + its owner login

The operator dashboard (assistant/operator/, README "Operator dashboard") answers ONLY on OPERATOR_HOST (default
operator.localhost); no clinic address reaches it, and it does not exist when CLINIC_ROUTES=channels.

The pilot runs ONE server process (REVIEW-2 N1-4, README "Going live"): this platform, with a tunnel in front of it
(scripts/noor_server.py). An address that is no clinic's (the tunnel's, e.g. x.trycloudflare.com) reaches only the
webhooks: WhatsApp and Instagram/Messenger routed by number or account as above, and Twilio's /api/phone/twilio/* for
the clinic in CHANNELS_CLINIC (.env; default: the demo clinic). A request that came through Cloudflare
(cf-connecting-ip) never counts as this laptop's own 127.0.0.1 / *.localhost addresses, whatever Host it carries, so a
tunnel can never open a chat page, a dashboard or the operator. Dashboard edits are applied in this one process, so
WhatsApp and phone patients get the same facts at once (a second process kept its own copy).
"""

from __future__ import annotations

import hmac
import json
import os
import threading
from pathlib import Path

from ..channels.whatsapp import verify_signature
from ..core import logs
from ..core.config import ROOT, load_config, load_env_file
from ..tenants import TENANTS
from .app import create_app

WEBHOOK = "/api/whatsapp/webhook"
META_WEBHOOK = "/api/meta/webhook"   # Instagram + Messenger: routed by the clinic's Page / Instagram account id
PHONE_HOOKS = "/api/phone/twilio/"   # Twilio: on a non-clinic address, to the clinic in CHANNELS_CLINIC
DEFAULT_HOSTS = {"127.0.0.1", "localhost"}
log = logs.get("platform")


def _local(host: str) -> bool:
    return host in DEFAULT_HOSTS or host == "::1" or host.endswith(".localhost")


async def _send_plain(send, status: int, body: bytes, ctype: bytes = b"text/plain; charset=utf-8") -> None:
    await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", ctype), (b"x-frame-options", b"DENY")]})
    await send({"type": "http.response.body", "body": body})


async def _read_body(receive) -> bytes:
    body, more = b"", True
    while more:
        msg = await receive()
        body += msg.get("body", b"")
        more = msg.get("more_body", False)
    return body


class Platform:
    def __init__(self, tenants_dir: Path = TENANTS, default_app=None, llm=None, operator_host: str | None = None):
        load_env_file(ROOT / ".env")
        self.apps: dict[str, object] = {}       # slug -> app
        self.hosts: dict[str, str] = {}         # host -> slug
        self.paths: dict[str, tuple[Path, Path]] = {}   # slug -> (settings file, database) of a tenants/ folder
        self.tenants_dir, self.llm, self.operator_host = tenants_dir, llm, None
        self.log = logs.get("platform")
        if default_app is not None:
            self.apps["default"] = default_app
            for h in DEFAULT_HOSTS:
                self.hosts[h] = "default"
        for folder in sorted(p for p in tenants_dir.glob("*") if (p / "clinic.yaml").exists()) if tenants_dir.exists() else []:
            self.add(folder)
        self.operator = self._operator(operator_host)
        self.log.info("platform: %d clinic(s): %s", len(self.apps), ", ".join(self.apps))

    def add(self, folder: Path) -> str:
        """Loads one tenants/<slug>/ folder (at startup, or when the operator dashboard creates a client)."""
        slug, cfg_path, db_path = folder.name, folder / "clinic.yaml", folder / "data" / "clinic.db"
        hosts = [h.lower().strip() for h in (load_config(cfg_path).raw.get("hosts") or [])] + [f"{slug}.localhost"]
        for h in hosts:
            if h in self.hosts or h == self.operator_host:
                raise ValueError(f"host {h} is claimed twice ({self.hosts.get(h, 'operator')} and {slug})")
        self.apps[slug] = create_app(config_path=str(cfg_path), db_path=db_path, llm=self.llm)
        self.paths[slug] = (cfg_path, db_path)
        for h in hosts:
            self.hosts[h] = slug
        return slug

    def _operator(self, host: str | None):
        """The operator dashboard (assistant/operator/): ONLY on its own address (OPERATOR_HOST, default
        operator.localhost), never on a client's address, and not at all on the channels-only (tunnel) server."""
        host = (os.environ.get("OPERATOR_HOST", "operator.localhost") if host is None else host).lower().strip()
        if not host or os.environ.get("CLINIC_ROUTES") == "channels":
            return None
        if host in self.hosts:
            raise ValueError(f"OPERATOR_HOST {host} is a client's address ({self.hosts[host]})")
        from ..operator.app import create_operator_app
        self.operator_host = host
        return create_operator_app(self)

    def app_for(self, host: str):
        slug = self.hosts.get(host.split(":")[0].lower())
        return (slug, self.apps[slug]) if slug else (None, None)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                msg = await receive()
                if msg["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif msg["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        headers = dict(scope.get("headers") or [])
        host = headers.get(b"host", b"").decode("latin1").split(":")[0].lower()
        if b"cf-connecting-ip" in headers and _local(host):
            host = ""   # came through a Cloudflare tunnel: never this laptop's own addresses (webhooks only)
        if self.operator is not None and scope["type"] == "http" and host == self.operator_host:
            return await self.operator(scope, receive, send)   # its own address only (Platform._operator)
        slug, app = self.app_for(host)
        if app is None and scope["type"] == "http" and scope["path"] == WEBHOOK:
            return await self._shared_webhook(scope, receive, send)
        if app is None and scope["type"] == "http" and scope["path"] == META_WEBHOOK:
            return await self._shared_meta(scope, receive, send)
        if app is None and scope["type"] == "http" and scope["path"].startswith(PHONE_HOOKS):
            slug = os.environ.get("CHANNELS_CLINIC") or "default"   # the pilot clinic's phone line (one process)
            app = self.apps.get(slug)
        if app is None:
            return await _send_plain(send, 404, b"unknown clinic address")
        logs.tenant.set(slug)
        await app(scope, receive, send)

    async def _shared_meta(self, scope, receive, send):
        payload = await _verify_and_parse(scope, receive, send, os.environ.get("META_APP_SECRET") or os.environ.get("WHATSAPP_APP_SECRET", ""),
                                          os.environ.get("META_VERIFY_TOKEN") or os.environ.get("WHATSAPP_VERIFY_TOKEN", ""))
        if payload is None:
            return
        accounts = {str(e.get("id", "")) for e in payload.get("entry") or []}
        for slug, app in self.apps.items():
            meta = getattr(app.state, "meta", None)
            if meta and accounts & set(meta.ids):               # each clinic handles only its own page / account
                def run(meta=meta, slug=slug):
                    logs.tenant.set(slug)
                    meta.handle(payload)
                threading.Thread(target=run, daemon=True).start()
        await _send_plain(send, 200, b'{"ok":true}', b"application/json")

    # -- one Meta app for every clinic's WhatsApp ----------------------------------------------------------------
    async def _shared_webhook(self, scope, receive, send):
        payload = await _verify_and_parse(scope, receive, send, os.environ.get("WHATSAPP_APP_SECRET", ""),
                                          os.environ.get("WHATSAPP_VERIFY_TOKEN", ""))
        if payload is None:
            return
        numbers = {str(((ch.get("value") or {}).get("metadata") or {}).get("phone_number_id", ""))
                   for e in payload.get("entry") or [] for ch in e.get("changes") or []}
        taken: set[str] = set()   # one clinic per number, even if two were set up with the same one (never two answers)
        for slug, app in sorted(self.apps.items(), key=lambda kv: kv[0] == "default"):   # a clinic folder before the demo
            wa = getattr(app.state, "whatsapp", None)
            if wa and wa.enabled and wa.phone_number_id in numbers - taken:   # each clinic handles only its own number
                taken.add(wa.phone_number_id)
                def run(wa=wa, slug=slug):
                    logs.tenant.set(slug)
                    wa.handle(payload)
                threading.Thread(target=run, daemon=True).start()
        await _send_plain(send, 200, b'{"ok":true}', b"application/json")


async def _verify_and_parse(scope, receive, send, secret: str, token: str):
    if scope["method"] == "GET":
        q = dict(p.split("=", 1) for p in scope.get("query_string", b"").decode().split("&") if "=" in p)
        ok = bool(token and q.get("hub.mode") == "subscribe" and hmac.compare_digest(q.get("hub.verify_token", ""), token))
        await _send_plain(send, 200 if ok else 403, q.get("hub.challenge", "").encode() if ok else b"forbidden")
        log.info("GET %s -> %s", scope["path"], 200 if ok else 403)   # Meta's check (the connect helper watches for it)
        return None
    body = await _read_body(receive)
    if not verify_signature(body, dict(scope.get("headers") or []).get(b"x-hub-signature-256", b"").decode(), secret):
        await _send_plain(send, 401, b"bad signature")
        return None
    try:
        return json.loads(body)
    except ValueError:
        await _send_plain(send, 400, b"bad json")
        return None


def build() -> Platform:
    return Platform(TENANTS, default_app=create_app())


app = build() if os.environ.get("CLINIC_NO_AUTOAPP") != "1" else None
