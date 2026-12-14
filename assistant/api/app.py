"""Builds the web application: settings, database, assistant, security middleware, then the route groups.

    uvicorn assistant.api.app:app --port 8000

Route groups: api/customer.py (the public chat), api/staff_auth.py + staff.py (login and users; dashboard, documents),
api/channels.py (WhatsApp, Instagram, Messenger webhooks) and api/phone.py (phone calls); channel logic in
assistant/channels/.
Staff pages of the upgrade wave: api/reception.py, patients.py, inbox.py, calendar.py.
"""

import logging
import os
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from ..ai.agent import Assistant
from ..ai.llm import LLM
from ..channels.codes import CodeDelivery
from ..clinic_setup import apply_profile, load_profile, top_up_slots
from ..reminders import Reminders
from .. import ops
from ..channels.sms import Sms, test_numbers
from ..core import logs
from ..core.config import ROOT, Config, load_config, load_env_file
from ..core.metrics import METRICS
from ..core.store import Store, seed_demo
from ..knowledge.library import Library
from . import calendar, channels, clinic_settings, customer, inbox, patients, phone, reception, staff
from .security import RateLimiter, ip_hash, security_headers

MAX_BODY = 6 * 1024 * 1024
EMBEDDABLE = {"/", "/embed"}   # the only pages another site may frame (the chat)
log = logging.getLogger("assistant")   # the logger logs.setup configures


@dataclass
class Deps:
    """Everything a route needs, passed to the route groups (no globals)."""
    cfg: Config
    store: Store
    library: Library
    bot: Assistant
    limiter: RateLimiter
    salt: str

    def client(self, request: Request) -> str:
        return ip_hash(request.client.host if request.client else "", self.salt)

    def limit(self, key: str, n: int, window: float):
        if not self.limiter.allow(key, n, window):
            raise HTTPException(429, "طلبات كثيرة، انتظر شوي وحاول مرة ثانية.")


def _build(config_path: str | None, db_path: str | None, llm: LLM | None) -> Deps:
    """Settings (the model may be switched by environment), database, documents, assistant, free slots."""
    cfg = load_config(config_path)
    if os.environ.get("CLINIC_MODEL_PRIMARY"):   # try another model without editing the settings file
        cfg["llm"]["primary"]["model"] = os.environ["CLINIC_MODEL_PRIMARY"]
    if os.environ.get("CLINIC_MODEL_FALLBACK"):
        cfg["llm"]["fallback"]["model"] = os.environ["CLINIC_MODEL_FALLBACK"]
    if os.environ.get("CLINIC_LLM_BASE_URL"):   # point the primary server at a self-hosted model (llama-server, Ollama, ...)
        cfg["llm"]["primary"]["base_url"] = os.environ["CLINIC_LLM_BASE_URL"]
        cfg["llm"]["primary"].pop("api_key_env", None)   # local servers need no key
    if os.environ.get("CLINIC_LLM_API_KEY_ENV"):
        cfg["llm"]["primary"]["api_key_env"] = os.environ["CLINIC_LLM_API_KEY_ENV"]   # after the base-url switch, for self-hosted servers that do need a key
    if os.environ.get("CLINIC_LLM_LOCAL_ONLY") == "1":   # patient messages never leave the clinic: primary server only
        cfg["llm"]["fallback"] = None
        cfg["llm"]["more_fallbacks"] = []
    store = Store(db_path or os.environ.get("CLINIC_DB", ROOT / "data" / "clinic.db"))
    if cfg.security.get("demo_data", cfg.security["demo_mode"]):   # fictional patients/doctors: the demo only
        seed_demo(store)
    library = Library(store, cfg.articles() + [cfg.doctors_article(store)])
    bot = Assistant(cfg, store, library, llm or LLM(cfg["llm"]))
    apply_profile(cfg, bot, library, store, load_profile(store))   # facts the owner set in the dashboard win
    top_up_slots(store)                                          # free slots from doctors' weekly schedules
    salt = store.setting("ip_salt", "") or secrets.token_hex(16)
    store.set_setting("ip_salt", salt)
    store.purge_if_due(cfg.limits["keep_conversations_days"], every_seconds=0)   # at startup
    return Deps(cfg, store, library, bot, RateLimiter(), salt)


def _start_timer(app: FastAPI, d: Deps) -> None:
    """Reminders, waiting-list offers and the daily jobs, every 5 minutes, even when nobody is chatting."""
    cfg, store = d.cfg, d.store
    reminders = Reminders(cfg, d.bot, store, app.state.whatsapp, app.state.sms)   # the one SMS client (also codes)
    app.state.reminders = app.state.whatsapp.reminders = reminders
    if os.environ.get("CLINIC_NO_SCHEDULER") == "1":
        return

    def loop():
        logs.tenant.set(cfg.slug)
        while True:
            try:
                reminders.run_once()
                if store.purge_if_due(cfg.limits["keep_conversations_days"]) is not None:   # once a day
                    top_up_slots(store)
                    ops.daily_backup(store, cfg.slug, cfg.clinic["name"])
                q = cfg.raw.get("quality") or {}
                if q.get("nightly_redteam") and ops.nightly_due(int(q.get("hour", 3))):
                    ops.nightly_redteam(store, cfg.clinic["name"])   # once per night per server (costs AI usage)
            except Exception:
                log.exception("timer jobs failed")
            time.sleep(300)
    threading.Thread(target=loop, name=f"timer-{cfg.slug}", daemon=True).start()


def _wire_codes(app: FastAPI, d: Deps) -> None:
    """One-time codes: WhatsApp first, SMS as an optional backup (channels/codes.py), behind one demo-safe gate."""
    cfg, wa, sms = d.cfg, app.state.whatsapp, app.state.sms
    available = {"whatsapp": (wa.can_send_codes, wa.send_code), "sms": (sms.ready, sms.send_code)}   # send_code: the full code message
    order = cfg.security.get("code_channels") or ["whatsapp", "sms"]
    senders = [(n, available[n][1]) for n in order if n in available and available[n][0]]
    d.bot.code_sender = CodeDelivery(cfg.security["demo_mode"], senders, test_numbers(cfg))
    app.state.codes = d.bot.code_sender
    if not cfg.security["demo_mode"] and not senders:
        log.error("demo_mode is off but no way to send codes (WhatsApp code template or SMS): see README")
    log.info("one-time codes: %s", " then ".join(d.bot.code_sender.names) or "shown on screen (demo)")


def _middleware(app: FastAPI, d: Deps) -> None:
    """Every request: a trace id, the hourly look at the daily jobs, the body limit, the security headers, one log line.
    Only the chat pages may be embedded, and only by the clinic's own sites (security.frame_ancestors). The dashboard
    and the API can never be framed (clickjacking), whatever the setting says."""
    cfg, store = d.cfg, d.store
    headers = security_headers([], cfg.security["https_only_cookies"])
    chat_headers = security_headers(cfg.security["frame_ancestors"], cfg.security["https_only_cookies"])
    purge_check = {"next": time.time() + 3600}             # looked at once an hour, done once a day

    @app.middleware("http")
    async def every_request(request: Request, call_next):
        trace = logs.new_trace()
        t0 = time.monotonic()
        if time.time() >= purge_check["next"]:
            purge_check["next"] = time.time() + 3600
            try:
                if store.purge_if_due(cfg.limits["keep_conversations_days"]) is not None:   # old conversations out, new free slots in
                    top_up_slots(store)
            except Exception:
                log.exception("scheduled daily jobs failed")
        if int(request.headers.get("content-length") or 0) > MAX_BODY:
            METRICS.inc("noor_http_requests_total", {"method": request.method, "status": "413"})
            METRICS.observe("noor_http_request_seconds", time.monotonic() - t0, {"method": request.method})
            return JSONResponse({"detail": "too large"}, status_code=413, headers={"X-Request-ID": trace})
        try:
            response = await call_next(request)
        except Exception:
            log.exception("unhandled error on %s %s", request.method, request.url.path)
            response = JSONResponse({"detail": "صار خطأ في النظام. رقم المتابعة: " + trace}, status_code=500)
        for k, v in (chat_headers if request.url.path in EMBEDDABLE else headers).items():
            response.headers.setdefault(k, v)
        response.headers["X-Request-ID"] = trace
        level = logging.WARNING if response.status_code >= 400 else logging.INFO
        log.log(level, "%s %s -> %s %dms", request.method, request.url.path.split("/api/chat/")[0] + (
            "/api/chat/…" if "/api/chat/" in request.url.path else ""), response.status_code, (time.monotonic() - t0) * 1000)
        METRICS.inc("noor_http_requests_total", {"method": request.method, "status": str(response.status_code)})
        METRICS.observe("noor_http_request_seconds", time.monotonic() - t0, {"method": request.method})
        return response


def _pages(app: FastAPI, d: Deps) -> None:
    """The chat page (also embeddable), the dashboard, the static files and the health check."""
    web = ROOT / "web"
    app.mount("/static", StaticFiles(directory=web), name="static")

    @app.get("/")
    def chat_page():
        return FileResponse(web / "chat.html")

    @app.get("/embed")
    def embed_page():
        """The chat alone, for the clinic's own website (web/widget.js opens it in a panel)."""
        return FileResponse(web / "chat.html")

    @app.get("/admin")
    def admin_page():
        return FileResponse(web / "admin.html")

    @app.get("/api/health")
    def health():
        try:
            with d.store.db() as c:
                c.execute("SELECT 1")
            db_ok = True
        except Exception:
            db_ok = False
        return {"ok": db_ok, "models": [{"model": e.model, "available": e.available()} for e in getattr(d.bot.llm, "endpoints", [])]}

    @app.get("/api/metrics")
    def metrics(request: Request):
        token = os.environ.get("CLINIC_METRICS_TOKEN")   # set it on servers the internet can reach
        if token and not secrets.compare_digest(request.headers.get("authorization", "").encode(),
                                                ("Bearer " + token).encode()):
            raise HTTPException(401, "metrics token required")
        return PlainTextResponse(METRICS.render(), media_type="text/plain; version=0.0.4")


def create_app(config_path: str | None = None, db_path: str | None = None, llm: LLM | None = None) -> FastAPI:
    load_env_file(ROOT / ".env")
    logs.setup(Path(os.environ.get("CLINIC_LOG_DIR", ROOT / "logs")))
    deps = _build(config_path, db_path, llm)
    cfg = deps.cfg
    app = FastAPI(title="Clinic Assistant", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.bot, app.state.store, app.state.library, app.state.deps = deps.bot, deps.store, deps.library, deps
    app.state.sms = Sms(cfg)
    if cfg.security["demo_mode"] and test_numbers(cfg):
        deps.store.upsert_test_patient(sorted(test_numbers(cfg))[0])   # a demo file with YOUR phone, to receive a real code
    _middleware(app, deps)
    if os.environ.get("CLINIC_ROUTES") == "channels":
        # A webhook-only copy: ONLY the channel webhooks exist here. No chat page, no dashboard, no API. Not for a
        # pilot: a second process keeps its own copy of the facts (REVIEW-2 N1-4); the connect helpers now put the
        # tunnel in front of the one platform server, which serves only the webhooks on the tunnel's address.
        calendar.wire(deps)                 # closures and Ramadan hours reach the WhatsApp answers too
        channels.register(app, deps)
        phone.register(app, deps, full=False)
    else:
        _pages(app, deps)
        customer.register(app, deps)
        staff.register(app, deps)
        clinic_settings.register(app, deps)
        for upgrade in (reception, patients, inbox, calendar):   # docs/UPGRADE-PLAN.md work packages 4, 3, 5, 2
            upgrade.register(app, deps)
        channels.register(app, deps)
        phone.register(app, deps)
    _wire_codes(app, deps)
    _start_timer(app, deps)
    return app


app = create_app() if os.environ.get("CLINIC_NO_AUTOAPP") != "1" else None
