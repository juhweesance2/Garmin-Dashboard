"""Oura -> data/oura.json.

Oura covers steps, sleep and recovery all day; Garmin covers workouts. This file only signs in,
downloads and normalises. How the two devices are combined lives in devices.py.

Sign-in is OAuth. The access token lasts about 30 days, and each refresh token works once, so the
newest pair is kept in data/oura_token.enc, encrypted with a key made from OURA_CLIENT_SECRET. In
GitHub Actions the renewal runs as its own step and is pushed straight away (update.yml): if a later
step failed first, the only working refresh token would be lost and Oura would have to be reconnected.

Commands (used by the workflows):
    python -m dashboard.oura link      print the approval link
    python -m dashboard.oura connect   trade the code in OURA_CODE for the first token
    python -m dashboard.oura renew     renew the token if it is close to expiring
"""
import base64
import json
import os
import sys
import time
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlencode, urlparse

from .util import num

AUTHORIZE_URL = "https://cloud.ouraring.com/oauth/authorize"
TOKEN_URL = "https://api.ouraring.com/oauth/token"
API = "https://api.ouraring.com/v2/usercollection/"
REDIRECT_URI = "http://localhost/oura"
SCOPES = "daily"            # daily summaries of sleep, activity and readiness; nothing else is asked for

FIRST_FETCH_DAYS = 60
FETCH_DAYS = 14             # the ring syncs through the phone, so nights can land days late
RENEW_BEFORE_DAYS = 10

RECONNECT = "Oura needs to be reconnected"


class OuraError(Exception):
    pass


def data_allowed():
    """Oura data may only be fetched or shown by GitHub Actions once the workflow has checked that the
    repository is private and has no GitHub Pages site. Anything but a clear yes means no."""
    return os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("OURA_PRIVATE_OK") == "true"

# ---------------------------------------------------------------- token


def _fernet(secret):
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"dashboard oura token v1").derive(secret.encode())
    return Fernet(base64.urlsafe_b64encode(key))


def _token_path(data_dir):
    return os.path.join(data_dir, "oura_token.enc")


def load_token(data_dir):
    try:
        with open(_token_path(data_dir), "rb") as f:
            blob = f.read()
    except FileNotFoundError:
        return None
    from cryptography.fernet import InvalidToken
    try:
        return json.loads(_fernet(os.environ["OURA_CLIENT_SECRET"]).decrypt(blob))
    except InvalidToken:
        raise OuraError(f"{RECONNECT}: the client secret changed since it was connected")


def save_token(data_dir, tok):
    tmp = _token_path(data_dir) + ".tmp"
    with open(tmp, "wb") as f:
        f.write(_fernet(os.environ["OURA_CLIENT_SECRET"]).encrypt(json.dumps(tok).encode()))
    os.replace(tmp, _token_path(data_dir))


def _token_request(form):
    import requests
    r = requests.post(TOKEN_URL, timeout=30, data={**form, "client_id": os.environ["OURA_CLIENT_ID"],
                                                   "client_secret": os.environ["OURA_CLIENT_SECRET"]})
    if r.status_code != 200:
        raise OuraError(f"Oura refused the sign-in (HTTP {r.status_code})")  # never print the body: it can echo tokens
    j = r.json()
    if not j.get("access_token") or not j.get("refresh_token"):
        raise OuraError("Oura's answer had no token in it")
    return {"access": j["access_token"], "refresh": j["refresh_token"], "expires": int(time.time()) + int(j.get("expires_in") or 86400)}


def approval_link(client_id):
    return AUTHORIZE_URL + "?" + urlencode({"response_type": "code", "client_id": client_id,
                                            "redirect_uri": REDIRECT_URI, "scope": SCOPES, "state": "dashboard"})


def code_from(pasted):
    """The code itself, or the whole address the browser landed on after approving."""
    pasted = (pasted or "").strip()
    if "code=" not in pasted and "error=" not in pasted:
        return pasted
    q = parse_qs(urlparse(pasted).query or pasted.lstrip("?"))
    if q.get("error"):
        raise OuraError(f"Oura says access was not approved ({q['error'][0]})")
    return (q.get("code") or [""])[0]


def connect(data_dir, pasted):
    code = code_from(pasted)
    if not code:
        raise OuraError("There is no code in what was pasted")
    save_token(data_dir, _token_request({"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI}))


def renew(data_dir, now=None):
    """True when a new token was saved (the caller must store the file at once)."""
    tok = load_token(data_dir)
    if not tok or tok["expires"] - (now or time.time()) > RENEW_BEFORE_DAYS * 86400:
        return False
    save_token(data_dir, _token_request({"grant_type": "refresh_token", "refresh_token": tok["refresh"]}))
    return True

# ---------------------------------------------------------------- normalizers


def _wall(iso):
    """Oura's local time with its offset dropped: the clock on the wall, which is what Garmin's times are too."""
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def _wall_ms(iso):
    t = _wall(iso)
    return int((t - datetime(1970, 1, 1)).total_seconds() * 1000) if t else None


def norm_sleep(rows):
    """{day: night}. A day can hold several records: the main night is the longest "long_sleep", and naps
    never replace it."""
    out = {}
    for r in rows:
        total = num(r.get("total_sleep_duration"))
        if r.get("type") != "long_sleep" or not r.get("day") or not total:
            continue
        if r["day"] in out and out[r["day"]]["sleep"]["totalSec"] >= total:
            continue
        g = lambda k: num(r.get(k))
        out[r["day"]] = {
            "sleep": {"totalSec": total, "deepSec": g("deep_sleep_duration"), "lightSec": g("light_sleep_duration"),
                      "remSec": g("rem_sleep_duration"), "awakeSec": g("awake_time"),
                      "start": _wall_ms(r.get("bedtime_start")), "end": _wall_ms(r.get("bedtime_end"))},
            "rhr": g("lowest_heart_rate"), "hrv": g("average_hrv"),
        }
    return out


def off_spans(class5, start_iso):
    """Times the ring was off, from the day's 5-minute classes ("0" = not worn), as [start, end] wall-clock pairs."""
    t0 = _wall(start_iso)
    spans, begin = [], None
    if not t0 or not class5:
        return spans
    for i, c in enumerate(class5 + "."):
        if c == "0" and begin is None:
            begin = i
        elif c != "0" and begin is not None:
            spans.append([(t0 + timedelta(minutes=5 * k)).isoformat(timespec="minutes") for k in (begin, i)])
            begin = None
    return spans


def norm_activity(r):
    g = lambda k: num(r.get(k))
    return {"steps": g("steps"), "activeKcal": g("active_calories"), "distanceM": g("equivalent_walking_distance"),
            "nonWearSec": g("non_wear_time"), "off": off_spans(r.get("class_5_min"), r.get("timestamp"))}


def readiness_level(score):
    """Oura's own bands."""
    return "OPTIMAL" if score >= 85 else "GOOD" if score >= 70 else "FAIR" if score >= 60 else "LOW"

# ---------------------------------------------------------------- fetch


def load(data_dir):
    try:
        with open(os.path.join(data_dir, "oura.json")) as f:
            return json.load(f)
    except Exception:
        return {}


def _save(data_dir, cache):
    with open(os.path.join(data_dir, "oura.json"), "w") as f:
        json.dump(cache, f, indent=0, sort_keys=True)


def _get(access, path, start, end):
    import requests
    rows, params = [], {"start_date": start.isoformat(), "end_date": end.isoformat()}
    while True:
        r = requests.get(API + path, params=params, headers={"Authorization": f"Bearer {access}"}, timeout=30)
        if r.status_code == 401:
            raise OuraError(RECONNECT)
        if r.status_code == 403:
            raise OuraError("Oura turned down the request. Check that your membership is active")
        if r.status_code != 200:
            raise OuraError(f"Oura {path} failed (HTTP {r.status_code})")
        j = r.json()
        rows += j.get("data") or []
        if not j.get("next_token"):
            return rows
        params["next_token"] = j["next_token"]


def collect(access, start, today, get=_get):
    """{day: record} for start..today. Oura has been seen treating end_date as "before this day" on the
    sleep endpoint, so every request asks for one day more on both sides and the extra days are dropped."""
    a, b = start - timedelta(days=1), today + timedelta(days=1)
    days = {}
    rec = lambda d: days.setdefault(d, {})
    for d, night in norm_sleep(get(access, "sleep", a, b)).items():
        rec(d).update(night)
    for r in get(access, "daily_sleep", a, b):
        if r.get("day") and num(r.get("score")) is not None:
            rec(r["day"])["sleepScore"] = r["score"]
    for r in get(access, "daily_readiness", a, b):
        if r.get("day") and num(r.get("score")) is not None:
            rec(r["day"])["readiness"] = {"score": r["score"], "level": readiness_level(r["score"])}
    for r in get(access, "daily_activity", a, b):
        if r.get("day"):
            rec(r["day"]).update(norm_activity(r))
    try:  # a bonus: a problem here must not cost the night's sleep
        for r in get(access, "daily_stress", a, b):
            if r.get("day") and num(r.get("stress_high")) is not None:
                rec(r["day"])["stress"] = {"highSec": r["stress_high"], "recoverySec": num(r.get("recovery_high"))}
    except OuraError as e:
        print(f"  · Oura daytime stress skipped: {e}")
    return {d: v for d, v in days.items() if start.isoformat() <= d <= today.isoformat()}


def refresh(data_dir, today):
    """Fetch recent days into data/oura.json. Returns the merged cache; a failure keeps the cached days."""
    if not data_allowed():
        print("  · Oura: this repository or its page is public, so nothing was fetched")
        return {}
    cache = load(data_dir)
    if not os.environ.get("OURA_CLIENT_SECRET"):
        print("  · Oura: not set up, skipping")
        return cache
    try:
        tok = load_token(data_dir)
        if not tok:
            print("  · Oura: not connected yet, skipping")
            return cache
        if tok["expires"] <= time.time():
            raise OuraError(RECONNECT)
        old = cache.get("days") or {}
        start = today - timedelta(days=(FETCH_DAYS if old else FIRST_FETCH_DAYS) - 1)
        fresh = collect(tok["access"], start, today)
        for d, r in fresh.items():
            old[d] = {**old.get(d, {}), **{k: v for k, v in r.items() if v is not None}}
        cache.update({"days": old, "lastSync": today.isoformat(), "lastError": None})
        print(f"  · Oura: {len(fresh)} days, {sum(1 for r in fresh.values() if r.get('sleep'))} nights")
    except Exception as e:  # Oura being down must never stop the Garmin sync
        cache["lastError"] = str(e) if isinstance(e, OuraError) else type(e).__name__
        print(f"  ! Oura sync failed (keeping cached numbers): {cache['lastError']}")
    _save(data_dir, cache)
    return cache


def main():
    cmd, data_dir = sys.argv[1], os.environ.get("OURA_DATA_DIR", "data")
    if not data_allowed():
        sys.exit("Stopped: this repository is public or still has a GitHub Pages site. Make the dashboard private first.")
    try:
        if cmd == "link":
            print(approval_link(os.environ["OURA_CLIENT_ID"]))
        elif cmd == "connect":
            connect(data_dir, os.environ.get("OURA_CODE") or json.load(open(os.environ["GITHUB_EVENT_PATH"]))["inputs"]["address"])
            print("Oura is connected.")
        elif cmd == "renew":
            print("Oura sign-in renewed." if renew(data_dir) else "Oura sign-in doesn't need renewing.")
        else:
            sys.exit(f"Unknown command {cmd}")
    except OuraError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
