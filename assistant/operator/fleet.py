"""The overview: one row per client (commercial data from operator.db + counts through its sector adapter), and the
totals: monthly recurring revenue (paying clients), trials ending in the next 7 days, payments due."""

from __future__ import annotations

from datetime import date, timedelta

from ..core.store import now_riyadh
from .sectors import adapter

SOON_DAYS = 7


def _day(s: str | None) -> date | None:
    try:
        return date.fromisoformat(s) if s else None
    except ValueError:
        return None


def monthly(client: dict, plans: dict) -> float:
    """What the client pays a month: its price (else its plan's price) plus its add-ons."""
    base = client["price"] if client["price"] is not None else plans.get(client["plan"], {}).get("monthly_price", 0)
    return float(base) + sum(float(plans[a]["monthly_price"]) for a in client["addons"] if a in plans)


def trial_days_left(client: dict, today: date) -> int | None:
    """Days left in the trial (0 on its last day; negative once it is over); None when not a trial or no end date."""
    end = _day(client["trial_end"])
    return (end - today).days if client["status"] == "trial" and end else None


def payment_due(client: dict, today: date) -> bool:
    """A paying client whose paid-until date is missing, past, or within the next 7 days."""
    paid = _day(client["paid_until"])
    return client["status"] == "paying" and (paid is None or paid <= today + timedelta(days=SOON_DAYS))


def totals(clients: list[dict], plans: dict, today: date) -> dict:
    left = [trial_days_left(c, today) for c in clients]
    return {
        "clients": len(clients),
        "mrr": round(sum(monthly(c, plans) for c in clients if c["status"] == "paying"), 2),
        "paying": sum(c["status"] == "paying" for c in clients),
        "trials": sum(c["status"] == "trial" for c in clients),
        "trials_ending": sum(d is not None and 0 <= d <= SOON_DAYS for d in left),
        "payments_due": sum(payment_due(c, today) for c in clients),
    }


def overview(platform, store, days: int = 30) -> dict:
    plans = {p["id"]: p for p in store.plans()}
    today = now_riyadh().date()
    rows = []
    for slug, app in platform.apps.items():
        c = store.client(slug)
        ad = adapter(c["sector"])
        hosts = [h for h, s in platform.hosts.items() if s == slug]
        rows.append({**c, **ad.profile(app, platform.paths.get(slug)), "slug": slug, "sector_label": ad.label,
                     "local_hosts": hosts, "monthly": monthly(c, plans), "trial_days_left": trial_days_left(c, today),
                     "payment_due": payment_due(c, today), "usage": ad.usage(app, days), "can_go_live": slug in platform.paths})
    return {"clients": rows, "totals": totals(rows, plans, today), "plans": list(plans.values()), "today": today.isoformat(), "days": days}


def all_alerts(platform, store) -> list[dict]:
    out = []
    for slug, app in platform.apps.items():
        ad = adapter(store.client(slug)["sector"])
        p = ad.profile(app, platform.paths.get(slug))
        out += [{**a, "client": slug, "client_name": p["name"], "hosts": p["hosts"]} for a in ad.alerts(app)]
    return sorted(out, key=lambda a: -a["at"])
