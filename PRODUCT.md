# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

One person: the owner, who runs and lifts and records workouts on a Garmin watch. They open the dashboard on a phone or a desktop to decide what to do today, log what the watch missed, and check whether training is working.

## Product Purpose

A personal health and fitness dashboard that turns Garmin and Cronometer data into a daily decision and an honest picture of progress toward three goals: Stronger, Lighter and Faster. It succeeds when the owner knows today's session at a glance, keeps to the plan, and can see whether each goal is moving.

## Positioning

It reads real watch and food data against the owner's own written training plan. Garmin Connect shows the data and the plan document shows the intent; this page puts them together.

## Operating Context

- **Today:** the plan, today's workout, readiness, daily activity, food, and logging.
- **Training:** the week-by-week plan against what was done, the weekly check-in, and workout history.
- **Progress:** goals, consistency, speed, strength, health trends, and food and weight.
- Syncs are scheduled three times a day, in the morning, afternoon and evening Pacific time. GitHub can run them late, so the page shows how old its data is.
- Runs and lifts come from the watch. Steps, sleep and recovery come from an Oura ring once it is connected; the watch is then worn only for workouts, and the two devices' readings are never mixed unconverted. Food totals and weigh-ins come from Cronometer. Notes, check-offs, moved workouts and check-in answers are entered on the page.

## Capabilities and Constraints

- One self-contained `index.html`, published by GitHub Pages and rebuilt by a GitHub Action. There is no server and no front-end framework.
- `dashboard/template.html` is the page source. `index.html` is generated, so never edit it by hand.
- Goals live in `goals.json` and the plan in `plan.json`. All statistics are computed in Python, in `dashboard/stats.py`.
- Saving from the page needs a GitHub token pasted once per device. Without it, the page is read-only.
- The repository and site are public but ask search engines not to index them. Never put credentials, food names or private notes in the code, docs or design files.
- Logging must stay easy and automated. A separate lifting app is out of scope.
- Terms: Stronger, Lighter, Faster; Lift A and Lift B; Zone 2; minimum week; checkpoint; weekly check-in.

## Evidence on Hand

- Real synced data is in `data/`. Made-up data comes from `python -m dashboard --mock --data-dir /tmp/mock --out preview.html`.
- Metrics can be missing or partial. Show that plainly, and never fill a gap with an invented number.

## Product Principles

1. Today's decision comes first; detail is one tap away.
2. Tie every number to a goal, a target or the owner's own normal range.
3. Be honest about missing, late or partial data.
4. Reward consistency. A minimum week counts as a win.
5. Prefer automatic data to manual entry.

## Accessibility & Inclusion

- Never use red versus green as the only signal. Pair status color with an icon or word and a clear difference in lightness.
- Everything must work by touch on a phone as well as with a mouse, in light and dark themes.
