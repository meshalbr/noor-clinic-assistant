"""The operator dashboard: the business owner manages ALL clients (tenants) of the platform from one page.

    store.py    data/operator.db: operator account, sessions, plans and add-ons, each client's commercial data, audit
    auth.py     login (password + required authenticator code), lockout, session cookie, CSRF
    sectors.py  one adapter per sector (clinic today): the counts, alerts, pause switch, go-live and creation
    fleet.py    the overview: rows, totals (monthly revenue, trials ending, payments due)
    app.py      the routes, served only on OPERATOR_HOST (api/platform.py)

It reads COUNTS from the clients' own databases, never names, IDs, phone numbers or message text.
"""
