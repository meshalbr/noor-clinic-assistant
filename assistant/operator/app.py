"""The operator dashboard's web app, mounted by api/platform.py on OPERATOR_HOST only (never on a client's address,
never on the channels-only tunnel server). Every action needs the session and its CSRF token and is audited."""

from __future__ import annotations

import os
import secrets
from datetime import timedelta

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..api.security import RateLimiter, ip_hash, security_headers
from ..core.config import ROOT
from ..core.store import now_riyadh
from ..tenants import SLUG
from . import auth, fleet
from .sectors import SECTORS, adapter
from .store import STATUSES, OpStore, operator_db_path

DATE = r"^(\d{4}-\d{2}-\d{2})?$"
TRIAL_DAYS = 14   # the trial agreement (docs): 14 days


class Switch(BaseModel):
    on: bool


class Commercial(BaseModel):
    sector: str = "clinic"
    plan: str
    price: float | None = Field(default=None, ge=0, le=1_000_000)
    addons: list[str] = []
    status: str
    trial_start: str | None = Field(default=None, pattern=DATE)
    trial_end: str | None = Field(default=None, pattern=DATE)
    paid_until: str | None = Field(default=None, pattern=DATE)
    notes: str = Field(default="", max_length=2000)


class NewClient(BaseModel):
    slug: str = Field(min_length=2, max_length=30)
    name: str = Field(min_length=2, max_length=120)
    host: str = Field(min_length=3, max_length=120, pattern=r"^[a-z0-9.-]+$")
    sector: str = "clinic"
    plan: str = "basic"


def create_operator_app(platform, store: OpStore | None = None) -> FastAPI:
    store = store or OpStore(operator_db_path(platform.tenants_dir))
    host = platform.operator_host or ""
    secure = os.environ.get("OPERATOR_HTTPS", "0" if host.endswith("localhost") else "1") == "1"
    app = FastAPI(title="Noor operator", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store
    limiter, salt, headers = RateLimiter(), secrets.token_hex(16), security_headers([], secure)

    @app.middleware("http")
    async def every_request(request: Request, call_next):
        if int(request.headers.get("content-length") or 0) > 64 * 1024:
            return JSONResponse({"detail": "too large"}, status_code=413, headers=headers)
        response = await call_next(request)
        for k, v in headers.items():
            response.headers.setdefault(k, v)
        return response

    operator = auth.register(app, store, limiter, lambda r: ip_hash(r.client.host if r.client else "", salt), secure)
    web = ROOT / "web"
    app.mount("/static", StaticFiles(directory=web), name="static")

    @app.get("/")
    def page():
        return FileResponse(web / "operator.html")

    def audit(user, event: str, slug: str | None = None, detail: dict | None = None):
        with store.db() as c:
            store.audit(c, user["username"], event, slug, detail)

    def client_app(slug: str):
        if slug not in platform.apps:
            raise HTTPException(404, "العميل غير موجود")
        return platform.apps[slug]

    def admin_url(request: Request, slug: str, hosts: list[str]) -> str:
        """Link to the client's own dashboard: its address (on this laptop <slug>.localhost, same port)."""
        port = f":{request.url.port}" if request.url.port else ""
        local = host.endswith("localhost") or not hosts
        name = next((h for h in [f"{slug}.localhost", "localhost"] if platform.hosts.get(h) == slug), "") if local else hosts[0]
        return f"{request.url.scheme}://{name}{port}/admin"

    @app.get("/api/operator/overview")
    def overview(request: Request, user=Depends(operator)):
        data = fleet.overview(platform, store)
        for r in data["clients"]:
            r["admin_url"] = admin_url(request, r["slug"], r["hosts"])
        data["sectors"] = [{"id": k, "label": a.label} for k, a in SECTORS.items()]
        return data

    @app.get("/api/operator/alerts")
    def alerts(request: Request, user=Depends(operator)):
        return [a | {"admin_url": admin_url(request, a["client"], a["hosts"])} for a in fleet.all_alerts(platform, store)]

    @app.get("/api/operator/audit")
    def audit_log(user=Depends(operator)):
        with store.db() as c:
            return [dict(r) for r in c.execute("SELECT at, actor, event, client, detail FROM audit ORDER BY id DESC LIMIT 200")]

    @app.post("/api/operator/clients/{slug}/assistant")
    def switch(slug: str, body: Switch, user=Depends(operator)):
        adapter(store.client(slug)["sector"]).set_assistant(client_app(slug), body.on, user["username"])
        audit(user, "assistant_resumed" if body.on else "assistant_paused", slug)
        return {"ok": True, "assistant_on": body.on}

    @app.post("/api/operator/clients/{slug}/commercial")
    def commercial(slug: str, body: Commercial, user=Depends(operator)):
        client_app(slug)
        plans = {p["id"]: p for p in store.plans()}
        if body.plan not in plans or plans[body.plan]["kind"] != "plan":
            raise HTTPException(400, "باقة غير معروفة")
        if any(a not in plans or plans[a]["kind"] != "addon" for a in body.addons):
            raise HTTPException(400, "إضافة غير معروفة")
        if body.status not in STATUSES or body.sector not in SECTORS:
            raise HTTPException(400, "حالة أو قطاع غير معروف")
        new = body.model_dump() | {k: getattr(body, k) or None for k in ("trial_start", "trial_end", "paid_until")}
        old = store.client(slug)
        changed = {k: v for k, v in new.items() if old.get(k) != v}
        with store.tx() as c:
            store.save_client(c, slug, new)
            store.audit(c, user["username"], "commercial_saved", slug,
                        {k: ("…" if k == "notes" else v) for k, v in changed.items()})
        return {"ok": True, "changed": sorted(changed)}

    @app.get("/api/operator/clients/{slug}/go-live")
    def go_live_check(slug: str, user=Depends(operator)):
        client_app(slug)
        if slug not in platform.paths:
            raise HTTPException(400, "هذا العرض التجريبي للخادم، ما يتحول لعميل حقيقي")
        return adapter(store.client(slug)["sector"]).go_live_check(platform.paths[slug])

    @app.post("/api/operator/clients/{slug}/go-live")
    def go_live(slug: str, user=Depends(operator)):
        check = go_live_check(slug, user)
        try:
            warnings = adapter(store.client(slug)["sector"]).go_live(platform.paths[slug])
        except ValueError as e:
            audit(user, "go_live_refused", slug, {"block": check["block"]})
            raise HTTPException(400, {"message": "ما تم التفعيل", "block": check["block"] or [str(e)]})
        audit(user, "went_live", slug, {"check": warnings})
        return {"ok": True, "check": warnings, "restart_needed": True}

    @app.post("/api/operator/clients")
    def new_client(body: NewClient, user=Depends(operator)):
        if not SLUG.match(body.slug) or body.sector not in SECTORS:
            raise HTTPException(400, "الاسم المختصر: 2-30 حرف إنجليزي صغير أو رقم أو -")
        if body.host in platform.hosts or body.host == platform.operator_host:
            raise HTTPException(400, "العنوان مستخدم")
        try:
            pw = adapter(body.sector).create(platform.tenants_dir, body.slug, body.name, body.host)
            platform.add(platform.tenants_dir / body.slug)
        except ValueError as e:
            raise HTTPException(400, str(e))
        today = now_riyadh().date()
        with store.tx() as c:
            store.save_client(c, body.slug, {"sector": body.sector, "plan": body.plan, "status": "trial", "trial_start": today.isoformat(),
                                             "trial_end": (today + timedelta(days=TRIAL_DAYS)).isoformat()})
            store.audit(c, user["username"], "client_created", body.slug, {"host": body.host, "sector": body.sector, "plan": body.plan})
        return {"ok": True, "slug": body.slug, "owner_user": "owner", "owner_password": pw}   # shown once, stored only as a hash

    return app
