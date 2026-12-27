"""Publish index.html to the private site: `python -m dashboard.publish`.

The site is a Cloudflare Worker that only serves files, with Cloudflare Access
(the sign-in) in front of it. The page holds health data, so this script never
uploads it to an address that opens without signing in:

- Sign-in is on: upload the real page, then check again that it's still locked.
- Sign-in is off, or the site doesn't exist yet: upload a blank placeholder.
- Can't tell (network trouble): change nothing and fail.

Needs CLOUDFLARE_API_TOKEN. Without it, nothing happens.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

WORKER = "my-dashboard"
WRANGLER = "wrangler@4.177.0"
API = "https://api.cloudflare.com/client/v4"
MARKER = "private-site-placeholder"
PLACEHOLDER = f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="robots" content="noindex">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Private site</title>
<body style="font:17px system-ui;margin:3rem 1.5rem"><!-- {MARKER} -->
<p>This site isn't locked yet, so nothing is shown here.</p>
<p>In Cloudflare, open this Worker's Access tab and turn on sign-in for all traffic. Then run a sync.</p></body></html>
"""
HEADERS = """/*
  X-Robots-Tag: noindex, nofollow, noarchive
  X-Frame-Options: DENY
  X-Content-Type-Options: nosniff
"""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def get(url, headers=None):
    """(status, headers, body) without following redirects."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (dashboard publish check)", **(headers or {})})
    try:
        with OPENER.open(req, timeout=30) as r:
            return r.status, r.headers, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode("utf-8", "replace")


def api(path, token):
    status, _, body = get(API + path, {"Authorization": f"Bearer {token}"})
    data = json.loads(body) if body.startswith("{") else {}
    if status != 200 or not data.get("success"):
        raise RuntimeError(f"Cloudflare API {path.split('/')[-1]} answered {status}: {data.get('errors')}")
    return data["result"]


def find_site(token):
    """(account id, https address) of the site, from the token alone."""
    accounts = api("/accounts", token)
    if len(accounts) != 1:
        raise RuntimeError(f"The Cloudflare token can see {len(accounts)} accounts; it should be limited to one.")
    acc = accounts[0]["id"]
    sub = api(f"/accounts/{acc}/workers/subdomain", token)["subdomain"]
    return acc, f"https://{WORKER}.{sub}.workers.dev"


def is_login(status, headers):
    to = urlparse(headers.get("Location") or "")
    return status in (301, 302, 303, 307) and to.scheme == "https" and (to.hostname or "").endswith(".cloudflareaccess.com")


def check(url):
    """What a stranger gets: 'locked', 'missing', 'placeholder', 'open' or 'unknown'."""
    seen = []
    for path in ("/", "/index.html"):
        try:
            status, headers, body = get(url + path)
        except OSError as e:
            print(f"  {path}: no answer ({e})")
            return "unknown"
        print(f"  {path}: {status}")
        if is_login(status, headers):
            seen.append("locked")
        elif status == 404:
            seen.append("missing")
        elif status == 200:
            seen.append("placeholder" if MARKER in body else "open")
        elif status in (301, 302, 307, 308):
            seen.append("same")    # /index.html -> / on an unlocked site
        else:
            return "unknown"
    # Locked only if every path is. Otherwise report the most exposed answer.
    if all(s == "locked" for s in seen):
        return "locked"
    return next((s for s in ("open", "placeholder", "missing") if s in seen), "unknown")


def check_until(url, want, tries=6, wait=10):
    state = "unknown"
    for i in range(tries):
        state = check(url)
        if state in want:
            break
        if i < tries - 1:
            time.sleep(wait)
    return state


def deploy(page, account):
    """Upload one page (HTML text) as the whole site."""
    with tempfile.TemporaryDirectory() as tmp:
        site = os.path.join(tmp, "site")
        os.mkdir(site)
        for name, text in (("index.html", page), ("_headers", HEADERS), ("robots.txt", "User-agent: *\nDisallow: /\n")):
            with open(os.path.join(site, name), "w", encoding="utf-8") as f:
                f.write(text)
        with open(os.path.join(tmp, "wrangler.json"), "w") as f:
            json.dump({"name": WORKER, "compatibility_date": "2026-12-01", "workers_dev": True,
                       "preview_urls": False, "assets": {"directory": "site"}}, f)
        subprocess.run([shutil.which("npx") or "npx", "--yes", WRANGLER, "deploy"], cwd=tmp, check=True,
                       env={**os.environ, "CLOUDFLARE_ACCOUNT_ID": account, "WRANGLER_SEND_METRICS": "false"})


def main(page_path="index.html"):
    token = os.environ.get("CLOUDFLARE_API_TOKEN")
    if not token:
        print("No CLOUDFLARE_API_TOKEN, so there's no private site to publish to. Skipping.")
        return 0
    account, url = find_site(token)
    print(f"Checking what a visitor without a sign-in gets at {url}")
    before = check_until(url, ("locked", "missing", "placeholder", "open"), tries=3)
    if before == "unknown":
        print("::error::Couldn't tell whether the private site is locked, so nothing was uploaded.")
        return 1
    if before != "locked":
        deploy(PLACEHOLDER, account)
        if before == "open":
            print("::error::The private site was open without a sign-in. The dashboard was taken down from it. Turn Access back on, then run a sync.")
            return 1
        print(f"::warning::{url} isn't locked yet, so it only shows a placeholder. Turn on Access for all traffic, then run a sync.")
        return 0

    with open(page_path, encoding="utf-8") as f:
        deploy(f.read(), account)
    after = check_until(url, ("locked", "open"), tries=3)
    if after != "locked":
        deploy(PLACEHOLDER, account)
        print("::error::The private site wasn't locked after the upload, so the dashboard was taken down from it.")
        return 1
    print(f"Published. {url} asks for a sign-in.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
