# Fitness Dashboard: setup guide (v20)

The dashboard is a single `index.html` page on GitHub Pages. A GitHub Action
runs twice a day, pulls your data from Garmin Connect, and rebuilds the page.
There's no server and nothing to host.

## What's on the page

| View | Answers |
|---|---|
| **Today** | Today's call (train, go easy, or rest), today's workout, steps, intensity minutes, active calories, floors, and recovery (sleep, readiness, HRV, resting HR, Body Battery, stress) |
| **Training** | This week's plan against what you did, plan adherence, weekly training time by type, the full workout log (runs, strength, walks…) with splits and sets, and running detail (pace, efficiency, cadence) |
| **Progress** | Goal cards with start, current, target and status, Speed / Endurance / Strength progress rings, an "Am I improving?" table, race predictions, PRs, lift progression, health trends, and a consistency calendar |

## Files

| File | What it is | Edit it? |
|---|---|---|
| `goals.json` | Your goals: metric, target, start date, target date | **Yes** |
| `plan.json` | Your weekly routine (what's planned each weekday) | **Yes** |
| `manual_data.json` | Notes and "Mark done" check-offs saved from the page | Written by the page |
| `data/` | Cached Garmin data (one small file per day, plus activities) | Written by the Action |
| `dashboard/` | The code: `fetch.py` (Garmin), `stats.py` (all math), `template.html` (the page) | Only to change features |
| `update_dashboard.py` | The old v19 script, kept for rollback | No |

### Editing goals

Open `goals.json` on GitHub, click the pencil, change a `target` or `by` date, and commit.
The next sync (or **Actions → Update Garmin Dashboard → Run workflow**) recomputes everything.

- `"suggested": true` shows a *Suggested* tag. Set it to `false` once a goal is really yours.
- `"baseline": null` uses your value on the `start` date. Put a number there to fix it.
- Units: times in **seconds** (26:00 = 1560), pace in **minutes per mile** (10:30 = 10.5), weights in **lb**.
- Metrics you can use: `race_5k`, `race_10k`, `race_half`, `run_pace`, `efficiency`, `cadence`, `vo2max`,
  `runs_week`, `run_mi_week`, `intensity_week`, `strength_week`, `strength_volume`, `lift:<exercise>`
  (for example `lift:squat` or `lift:bench`, which matches any exercise name containing that word), `rhr`, `hrv`,
  `sleep_h`, `sleep_score`, `steps`, `weight`.
- `group` (`speed`, `strength`, `endurance`) decides which progress ring a goal counts toward.

Status rules: **Achieved** when you reach the target. With a `by` date, **Ahead / On track / Behind**
compares your progress so far with how much of the time has passed (±10%). Without a date, it's
**On track** while the 4-week trend is improving.

### Your 12-week plan

`goals.json` and `plan.json` hold your plan, *Stronger, Lighter, Faster* (Dec 7 to Feb 28). That covers the three goals with
their Feb 28 targets, the goal checkpoints (Dec 28, Jan 25, Feb 22), the weekly template, the three 4-week blocks,
each week's Thursday session and the HR zones. Measures computed from your runs:

- **Pace at HR 150**: a fit of pace against average HR across your last 4 weeks of runs, read at 150 bpm.
- **Long-run HR drift**: pace-to-heart-rate ratio, first third vs last third of the mile laps of your latest 4+ mi run.
- **Late cadence**: average cadence over the last 2 mile laps of that run.
- **Zone 2 share**: share of run miles from runs averaging HR 152 or lower.
- **Weight**: 7-day average of Garmin weigh-ins. It's empty until you weigh in.

### Editing the weekly plan

`plan.json` has a normal week in `days` and per-week overrides in `weeks` (by plan week 1-12). It lists sessions per weekday with a `cat` of `run`, `strength`, `walk`, `cycle` or `other`.
A planned session counts as done when Garmin has an activity of that type on that day, or when you tap
**Mark done** on the page (for sessions not recorded on the watch).

## Logging strength so it shows up

Start a **Strength** activity on the watch when you lift. Afterwards, open the activity in Garmin
Connect and check that each set has the right exercise, reps and **weight**. The dashboard reads the sets
and builds lifting volume and an estimated 1-rep max per exercise.

## Saving notes and check-offs (one-time, per device)

The page saves notes to `manual_data.json` in this repo through the GitHub API. Since v20 the token
is **not** stored in the page (the repo is public, so anyone could have read it). You paste it once on
each device, and it stays in that browser.

1. GitHub → Settings → Developer settings → **Fine-grained tokens** → Generate new token.
2. Repository access: **Only select repositories** → `Garmin-Dashboard`.
3. Permissions → Repository → **Contents: Read and write**. Nothing else.
4. Pick an expiration date (put a reminder in your calendar).
5. On the dashboard, tap the **pencil** icon at the top, paste the token, then tap **Save and test**.

You can remove the old `DASHBOARD_EDIT_TOKEN` Actions secret. v20 doesn't use it.

## Troubleshooting

| You see | Means | Fix |
|---|---|---|
| "Saving isn't set up on this device" | No token in this browser | Do the steps above on this device |
| "token has expired or is wrong (401)" | Token expired or mistyped | Make a new token and paste it again |
| "isn't allowed to make changes (403)" | Token lacks Contents: write | Edit the token's permissions |
| "can't open this repo (404)" | Token was made for another repo | Re-create it for Garmin-Dashboard |
| A card says "No data yet" | Garmin returned nothing for that metric | Normal for a day or two after setup. See "About this data" at the bottom of the page for coverage |
| "Synced …" chip at the top is amber | A scheduled sync ran late or was skipped by GitHub | Tap the chip, then **Sync now** (token needs Actions: read & write), or Actions → Update Garmin Dashboard → Run workflow |
| Page didn't change after a sync | Browser or Pages cache | Pull to refresh, or wait a minute. Pages can lag ~1 min behind the commit |
| Action log says "stopping backfill" | Garmin rate-limited or was down | Nothing to do. The next run continues |

The Action log prints a **data coverage** table every run, showing how many of the last 28 days had
each metric.

## Running locally

```bash
pip install garminconnect
python -m dashboard --mock --data-dir /tmp/mock --out preview.html   # made-up data, no login
GARMIN_EMAIL=… GARMIN_PASSWORD=… python -m dashboard                 # real data
python -m dashboard --no-fetch                                       # re-render from data/ only
```

Pushing to a `claude/**` branch runs **Preview dashboard**, which builds the page from real data and
commits it to that branch as `preview.html` without touching the live site.

## Rollback to v19

In `.github/workflows/update.yml`, change `python -m dashboard` back to `python update_dashboard.py`
and add the `DASHBOARD_EDIT_TOKEN` and `CARTO_API_KEY` env lines back. v19 is unchanged in the repo.

## Changelog

**v20 (Dec 2026): health & fitness rebuild**
- Three views (Today / Training / Progress), mobile bottom tab bar, light and dark themes. Visual style
  follows the Vexora reference: soft tinted cards and progress rings.
- All activity types, not only runs. Strength sessions include sets, reps, weights and estimated 1RM.
- Goals live in `goals.json`, and the weekly routine lives in `plan.json`, so nothing is hard-coded.
- Garmin data is cached in `data/`. Each run refreshes the last 3 days and backfills missing older days
  (up to 60 per run), so trends survive API hiccups.
- Edits made in Garmin Connect to workouts from the last 60 days (names, exercises, sets, reps, weights)
  show up at the next sync.
- All rolling stats (7-day, 4-week, 12-week) are computed in Python. Every card shows a comparison, and
  missing data shows an honest empty state.
- Notes and check-off token moved out of the public page into per-device browser storage. Error messages
  name the cause.
- Uses Pacific time for "today". Before, an evening run in UTC could already see tomorrow's date.
- Retired the race-specific sections (countdown, taper, goal reassessment), since the Nov 8 half is done.
- Dropped since v19: route maps (Leaflet and the CARTO key), drag-and-drop day swaps, the Google Fonts
  download (the page now uses system fonts and makes no network calls except saving).

## Nutrition from Cronometer (v22)

Cronometer has no public API and doesn't send food data to Garmin. The sync signs in to Cronometer the way its
website does and downloads the same daily-summary and biometrics CSVs as Cronometer's own export button
(`dashboard/cronometer.py`). Only daily totals (calories, protein, carbs, fat, fiber) and weigh-ins are kept,
in `data/nutrition.json`. No food names are stored, because this repo is public.

To turn it on, add two repository secrets: `CRONOMETER_USERNAME` and `CRONOMETER_PASSWORD`. Without them the
dashboard shows a "Cronometer isn't connected" card and everything else works as before.

It is unofficial, so a Cronometer site update can break it. When that happens the Action log shows
"Cronometer sync failed", the page keeps the last numbers, and nothing else is affected. If Cronometer changes
its web build, update `CRONOMETER_GWT_PERMUTATION` / `CRONOMETER_GWT_HEADER` (env overrides) in the workflow.

Where it shows: **Today** has a Food card (protein vs 150 g, calories, carb day). **Progress** has Food & weight
(weight vs the plan's weekly targets, protein and calories for 14 days, meal defaults). **Training** has the
Sunday check-in: sleep, training, protein and weight score themselves; knee/tendon and energy are tapped in
(saved to `manual_data.json` like notes). Days you didn't log are blank, not zero.

## Oura: steps, sleep and recovery

Oura covers the day and night, and the Garmin watch covers workouts. The sync won't touch Oura until this
repository is private **and** GitHub Pages is off, because the numbers are saved in `data/oura.json`.

Set it up once, on a computer:

1. At [developer.ouraring.com](https://developer.ouraring.com), create an application. Use
   `http://localhost/oura` as the redirect URI, exactly, and allow these scopes: `daily`, `spo2`, `heart_health`
   and `stress`. If the portal doesn't offer one of them, allow the rest and add a repository variable
   `OURA_SCOPES` that lists what you did allow, separated by spaces.
2. In this repository, open **Settings → Secrets and variables → Actions**. On the **Variables** tab add
   `OURA_CLIENT_ID`. On the **Secrets** tab add `OURA_CLIENT_SECRET`.
3. Open **Actions → Connect Oura → Run workflow** and leave the box empty. Open the finished run and tap the
   approval link in its summary.
4. After you approve, the browser shows a page that can't open. That's expected. Copy its whole address, run
   **Connect Oura** again right away, and paste the address into the box.

After that every sync renews the sign-in by itself. It is stored encrypted in `data/oura_token.enc`. If the
page says "Oura needs to be reconnected", repeat steps 3 and 4.

`daily` covers sleep, activity, readiness and temperature. `spo2` is blood oxygen. `heart_health` is
cardiovascular age and, as other apps have found, resilience. If Oura refuses one, only that measure stays empty.

How the two devices are combined (`dashboard/devices.py`):

- **Steps** come from Oura and are never added to Garmin's. If the ring was off during a run or walk, the watch's
  steps for just those minutes are added. If the ring was off for 4 hours or more, the higher count is used.
- **Resting HR and HRV** read differently on each device. After 7 nights wearing both, the usual difference is
  used to convert older watch nights and the resting HR goal. `goals.json` stays in watch terms.
- **Where a number came from** is shown beside it: Oura, Garmin, or Oura + Garmin when both contributed.
- **Your normal HRV range** on Oura appears after 14 nights.
- **Intensity minutes** come from the watch, so they count only the time you wear it.
- **Body Battery, floors and Garmin's stress score** aren't shown on days the watch wasn't worn overnight.

Preview with made-up nights: `python -m dashboard --mock --sample-oura --data-dir /tmp/mock --out preview.html`.
Tests: `python -m unittest discover tests`.

## Sync schedule and Sync now

`update.yml` runs about 8:30 AM, 2:00 PM and 8:00 PM Pacific, each with a backup slot ~80 minutes
later that only rebuilds if no sync landed in the last 100 minutes. GitHub starts scheduled jobs
late (often 1-4 hours) or drops them under load, which is why the backups exist.

To sync right away, tap the **Synced …** chip on the dashboard and then **Sync now**. It uses the
same token as notes; give that token **Actions: read & write** as well as Contents. The page
reloads itself about a minute after the sync finishes.

## Private site

The page can be published to a private address that asks for a sign-in: a Cloudflare Worker that only serves
files, with Cloudflare Access in front of it. The repository then goes private, which also takes the GitHub
Pages site down.

1. Create a Cloudflare account, turn on **Zero Trust** with the Free plan, and open **Workers & Pages** once.
2. Create an API token from the **Edit Cloudflare Workers** template, limited to that account. Save it in this
   repo as the Actions secret `CLOUDFLARE_API_TOKEN`.
3. Run **Actions → Publish private site**. The first run uploads only a blank placeholder.
4. In Cloudflare: **Workers & Pages → my-dashboard → Access → Protect this Worker behind Access → All traffic**.
   Choose the policy **Cloudflare account**, and set the session to one month. Don't use **Email domain** with
   `gmail.com`: it would let in anyone with a Gmail address.
5. Run **Publish private site** again. The real page goes up, and every sync updates it from then on.
6. Check the page on each device, then make the repository private.

`dashboard/publish.py` checks the address without a sign-in before and after each upload. If it opens without
one, the script replaces the page with the placeholder and the run fails. Only the built page is uploaded,
never `data/`.

A new address is a new site to the browser, so paste the GitHub token again once on each device.

## Moving planned workouts

Drag a planned session to another day (press and hold on a phone), or tap it and use **Move to**.
Moves save to `manual_data.json` under `"moves"` as `"<original date>|<type>": "<new date>"` and
count everywhere: Today's advice, plan adherence and the Sunday check-in. Drag it back to its
original day to undo. Same token as notes.
