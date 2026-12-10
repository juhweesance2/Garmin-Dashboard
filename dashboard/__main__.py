"""Entry point: `python -m dashboard` (live) or `python -m dashboard --mock --data-dir /tmp/mock --out preview.html`."""
import argparse
import json
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import VERSION
from .fetch import Cache, refresh
from .stats import Ctx, build_payload, print_coverage
from .render import render

TZ = ZoneInfo(os.environ.get("DASHBOARD_TZ", "America/Los_Angeles"))


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception as e:
        print(f"  ! could not read {path}: {e}")
        return default


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true", help="generate mock data instead of calling Garmin")
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--out", default="index.html")
    ap.add_argument("--today", help="YYYY-MM-DD override (testing)")
    ap.add_argument("--no-fetch", action="store_true", help="render from the existing cache only")
    ap.add_argument("--sample-nutrition", action="store_true", help="fill made-up food numbers (preview only, never committed)")
    args = ap.parse_args()

    # The Action runs in UTC; an evening Pacific run would otherwise see tomorrow's date.
    today = date.fromisoformat(args.today) if args.today else datetime.now(TZ).date()

    if args.mock:
        from .mock import generate
        cache = generate(args.data_dir, today)
    else:
        cache = Cache(args.data_dir)
        if not args.no_fetch:
            from garminconnect import Garmin
            client = Garmin(os.environ["GARMIN_EMAIL"], os.environ["GARMIN_PASSWORD"])
            client.login()
            refresh(client, cache, today)

    from . import cronometer
    nutrition = cronometer.load(args.data_dir)
    if not args.mock and not args.no_fetch:
        nutrition = cronometer.refresh(args.data_dir, today)
    if args.mock or args.sample_nutrition:
        from .mock import sample_nutrition
        nutrition = sample_nutrition(today)

    days = cache.days(today - timedelta(days=180), today)
    acts = list(cache.activities().values())
    details = {}
    ddir = os.path.join(args.data_dir, "details")
    for fn in os.listdir(ddir) if os.path.isdir(ddir) else []:
        if fn.endswith(".json"):
            details[fn[:-5]] = load_json(os.path.join(ddir, fn), {})

    goals = load_json("goals.json", {"goals": []})
    plan = load_json("plan.json", {"days": {}})
    manual = load_json("manual_data.json", {})

    fitness = cache.fitness()
    # Cronometer weigh-ins fill days Garmin has none for (Garmin wins on the same day)
    for d, w in (nutrition.get("weight") or {}).items():
        fitness.setdefault("weight", {}).setdefault(d, w)
    ctx = Ctx(days, acts, details, fitness, manual, plan, today)
    ctx.nut = nutrition
    meta = {
        "version": VERSION, "mock": args.mock,
        "generatedAt": datetime.now(TZ).strftime("%a %b %-d, %-I:%M %p"),
        "generatedAtISO": datetime.now(TZ).isoformat(timespec="seconds"),
        "repo": os.environ.get("GITHUB_REPOSITORY", "juhweesance2/Garmin-Dashboard"),
    }
    payload = build_payload(ctx, goals, meta)
    print_coverage(payload["meta"]["coverage"])
    render(payload, args.out)
    print(f"\nWrote {args.out} ({os.path.getsize(args.out) // 1024} KB)")


if __name__ == "__main__":
    main()
