"""Cronometer -> data/nutrition.json (daily totals + weigh-ins only).

Cronometer has no public API. This signs in the way the Cronometer website
does and downloads the same CSV files as its "Export data" button: the daily
nutrition summary and biometrics (for weigh-ins). Protocol values follow the
MIT-licensed cronometer-mcp / gocronometer projects.

It is unofficial, so a Cronometer site update can break it. Every step is
best-effort: on any failure the sync prints one line, keeps the cached
numbers, and the rest of the dashboard builds as usual.

Only daily totals are kept (no food names), because the repo is public.
"""
import csv
import io
import json
import os
import re
from datetime import timedelta

GWT_BASE = "https://cronometer.com/cronometer/"
GWT_PERMUTATION = os.environ.get("CRONOMETER_GWT_PERMUTATION", "7B121DC5483BF272B1BC1916DA9FA963")
GWT_HEADER = os.environ.get("CRONOMETER_GWT_HEADER", "2D6A926E3729946302DC68073CB0D550")
FETCH_DAYS = 45   # re-fetch this many recent days each sync (late logging gets picked up)

# CSV column -> our key
COLS = {
    "kcal": ("Energy (kcal)",),
    "protein": ("Protein (g)",),
    "carbs": ("Carbs (g)",),
    "netCarbs": ("Net Carbs (g)",),
    "fat": ("Fat (g)",),
    "fiber": ("Fiber (g)",),
    "sugar": ("Sugars (g)",),
}


def _num(v):
    try:
        f = float(str(v).replace(",", ""))
        return f if f == f else None
    except (TypeError, ValueError):
        return None


class Client:
    def __init__(self, username, password):
        import requests
        self.s = requests.Session()
        self.s.headers["User-Agent"] = "Mozilla/5.0 (fitness-dashboard)"
        self.username, self.password = username, password
        self.nonce = self.user_id = None

    def _gwt(self, body):
        r = self.s.post(GWT_BASE + "app", data=body, timeout=30, headers={
            "content-type": "text/x-gwt-rpc; charset=UTF-8",
            "x-gwt-module-base": GWT_BASE, "x-gwt-permutation": GWT_PERMUTATION})
        r.raise_for_status()
        if r.text.startswith("//EX"):
            raise RuntimeError("Cronometer rejected the request (site update? see dashboard/cronometer.py)")
        return r.text

    def login(self):
        page = self.s.get("https://cronometer.com/login/", timeout=30)
        page.raise_for_status()
        m = re.search(r'name="anticsrf"\s+value="([^"]+)"', page.text)
        if not m:
            raise RuntimeError("login page changed (no anticsrf token)")
        r = self.s.post("https://cronometer.com/login", timeout=30,
                        data={"anticsrf": m.group(1), "username": self.username, "password": self.password})
        r.raise_for_status()
        res = r.json()
        if res.get("error"):
            raise RuntimeError(f"login refused: {res['error']}")
        self.nonce = self.s.cookies.get("sesnonce")
        if not self.nonce:
            raise RuntimeError("login gave no session cookie")
        txt = self._gwt(f"7|0|5|{GWT_BASE}|{GWT_HEADER}|com.cronometer.shared.rpc.CronometerService|authenticate|"
                        "java.lang.Integer/3438268394|1|2|3|4|1|5|5|-300|")
        m = re.search(r"OK\[(\d+),", txt)
        if not m:
            raise RuntimeError("could not read the Cronometer user id")
        self.user_id = m.group(1)
        self.nonce = self.s.cookies.get("sesnonce") or self.nonce

    def export(self, kind, start, end):
        txt = self._gwt(f"7|0|8|{GWT_BASE}|{GWT_HEADER}|com.cronometer.shared.rpc.CronometerService|"
                        "generateAuthorizationToken|java.lang.String/2004016611|I|"
                        f"com.cronometer.shared.user.AuthScope/2065601159|{self.nonce}|1|2|3|4|4|5|6|6|7|8|{self.user_id}|3600|7|2|")
        m = re.search(r'"([^"]+)"', txt)
        if not m:
            raise RuntimeError("could not get an export token")
        r = self.s.get("https://cronometer.com/export", timeout=60, params={
            "nonce": m.group(1), "generate": kind, "start": start.isoformat(), "end": end.isoformat()})
        r.raise_for_status()
        rows = list(csv.DictReader(io.StringIO(r.text)))
        # shape only (column names, row count, date span), never values: the Action log is public
        cols = list(rows[0].keys()) if rows else []
        dates = sorted((x.get("Date") or x.get("Day") or "")[:10] for x in rows)
        print(f"  · Cronometer {kind}: {len(rows)} rows{f', {dates[0]} to {dates[-1]}' if dates else ''}; "
              f"content-type {r.headers.get('content-type', '?')}; columns {cols[:12]}")
        if kind == "dailySummary":
            nz = sum(1 for x in rows if (_num(x.get("Energy (kcal)")) or 0) > 0)
            print(f"    days with calories > 0: {nz}; protein column present: {'Protein (g)' in cols}")
        if kind == "biometrics":
            print(f"    metrics: {sorted({(x.get('Metric') or '').strip() for x in rows})[:20]}")
        return rows


def parse_daily(rows):
    out = {}
    for r in rows:
        d = (r.get("Date") or "")[:10]
        if not re.match(r"\d{4}-\d\d-\d\d$", d):
            continue
        rec = {}
        for key, names in COLS.items():
            for n in names:
                if n in r and _num(r[n]) is not None:
                    rec[key] = round(_num(r[n]), 1)
                    break
        if rec.get("kcal"):  # a day with nothing logged exports as zeros: treat as not logged
            out[d] = rec
    return out


def parse_weights(rows):
    """Biometrics CSV: Day, Group, Metric, Unit, Amount. Returns {date: {"kg": x}}."""
    out = {}
    for r in rows:
        if not (r.get("Metric") or "").strip().lower().startswith("weight"):
            continue
        d, amt, unit = (r.get("Day") or "")[:10], _num(r.get("Amount")), (r.get("Unit") or "").strip().lower()
        if not amt or not re.match(r"\d{4}-\d\d-\d\d$", d):
            continue
        out[d] = {"kg": round(amt / 2.20462 if unit.startswith("lb") else amt, 2), "src": "cronometer"}
    return out


def load(data_dir):
    try:
        with open(os.path.join(data_dir, "nutrition.json")) as f:
            return json.load(f)
    except Exception:
        return {}


def refresh(data_dir, today):
    """Fetch recent days into data/nutrition.json. Returns the merged cache."""
    cache = load(data_dir)
    user, pw = os.environ.get("CRONOMETER_USERNAME"), os.environ.get("CRONOMETER_PASSWORD")
    if not (user and pw):
        print("  · Cronometer: no CRONOMETER_USERNAME / CRONOMETER_PASSWORD secrets, skipping")
        return cache
    start = today - timedelta(days=FETCH_DAYS)
    try:
        c = Client(user, pw)
        c.login()
        daily = parse_daily(c.export("dailySummary", start, today))
        try:
            weights = parse_weights(c.export("biometrics", start, today))
        except Exception as e:
            weights = {}
            print(f"  ! Cronometer biometrics failed: {type(e).__name__}: {str(e)[:120]}")
    except Exception as e:
        cache["lastError"] = f"{type(e).__name__}: {str(e)[:160]}"
        print(f"  ! Cronometer sync failed (keeping cached numbers): {cache['lastError']}")
        _save(data_dir, cache)
        return cache
    days = cache.get("days") or {}
    # replace the refreshed window wholesale so deleted entries disappear too
    for k in [k for k in days if k >= start.isoformat()]:
        days.pop(k)
    days.update(daily)
    w = cache.get("weight") or {}
    w.update(weights)
    cache.update({"days": days, "weight": w, "lastSync": today.isoformat(), "lastError": None, "source": "cronometer"})
    _save(data_dir, cache)
    print(f"  · Cronometer: {len(daily)} logged days, {len(weights)} weigh-ins in the last {FETCH_DAYS} days")
    return cache


def _save(data_dir, cache):
    with open(os.path.join(data_dir, "nutrition.json"), "w") as f:
        json.dump(cache, f, indent=0, sort_keys=True)
