"""Deterministic mock data in the exact cache format fetch.py writes.

Used by `python -m dashboard --mock` to preview the page with no Garmin login.
Shapes mirror the real account (Tue/Thu/Sat runs since the Nov 8 half,
resting HR ~57, HRV baseline 47-60) but the numbers are invented. Strength
sessions are included so the strength views can be previewed, even though
the real account has none logged yet. A few gaps are deliberate, to exercise
the empty states (no sleep last night, a 3-day watch-off gap, no weigh-ins).
"""
import random
from datetime import date, timedelta

from .fetch import Cache

M_PER_MI = 1609.344


def mock_track(rnd, mi, pace, hr, drift):
    """A made-up out-and-back loop with rolling hills (shape only; location is generic)."""
    import math
    lat0, lon0 = 37.7694, -122.4862
    n = 220
    route, stream = [], []
    ang = rnd.uniform(0, 6.28)
    tacc = 0.0
    lat, lon = lat0, lon0
    for i in range(n):
        f = i / (n - 1)
        d = mi * f
        ang += rnd.uniform(-0.25, 0.25) + (0.03 if f > 0.5 else 0)
        step = mi * 1609.344 / n / 111000
        lat += math.sin(ang) * step
        lon += math.cos(ang) * step / math.cos(math.radians(lat0))
        if i % 2 == 0:
            route.append([round(lat, 5), round(lon, 5)])
        p = pace * (1 + 0.05 * math.sin(f * 9) + rnd.uniform(-0.02, 0.02))
        tacc += p * 60 * (mi / (n - 1)) if i else 0
        t = round(tacc)
        h = round(hr * (1 - drift / 2 + drift * f) + 4 * math.sin(f * 9) + rnd.uniform(-2, 2))
        el = round(20 + 18 * math.sin(f * 6.3) + 6 * math.sin(f * 21), 1)
        stream.append([round(d, 3), t, h, el])
    return {"route": route, "stream": stream}


def generate(root, today=None, seed=20):
    rnd = random.Random(seed)
    today = today or date.today()
    c = Cache(root)
    acts = {}
    aid = 90000000000
    race_day = date(2026, 11, 8)

    plan_start = date(2026, 12, 7)

    def add(d, cat, type_key, name, mi=None, pace=None, dur_min=None, hr=None, sets=None, race=False, drift=0.08):
        nonlocal aid
        aid += rnd.randint(10, 999)
        dur = (pace * mi * 60) if mi else dur_min * 60
        a = {"id": aid, "date": d.isoformat(), "start": f"{rnd.choice([7, 8, 9, 17, 18, 19])}:{rnd.randint(0, 59):02d}",
             "name": name, "typeKey": type_key, "cat": cat, "durationSec": round(dur), "movingSec": round(dur * 0.98),
             "distanceM": round(mi * M_PER_MI) if mi else None, "kcal": round(dur / 60 * (11 if cat == "run" else 6)),
             "avgHr": hr, "maxHr": hr + rnd.randint(8, 20) if hr else None,
             "aerobicTE": round(rnd.uniform(2.2, 3.8), 1), "anaerobicTE": round(rnd.uniform(0.3, 2.4), 1),
             "load": rnd.randint(40, 160), "cadence": round(rnd.uniform(158, 166)) if cat == "run" else None,
             "elevGainM": rnd.randint(5, 45) if cat == "run" else None, "sets": len(sets) if sets else None,
             "reps": sum(s["reps"] for s in sets) if sets else None, "modMin": 10, "vigMin": 20 if cat == "run" else 5,
             "isRace": race, "pr": False}
        acts[str(aid)] = a
        if cat == "run":
            n = int(mi)
            # drift: HR creeps up through the run at the same pace (decoupling)
            splits = [{"distM": M_PER_MI, "durSec": round(pace * 60 * rnd.uniform(0.98, 1.02)),
                       "avgHr": round(hr * (1 - drift / 2 + drift * k / max(1, n - 1))) + rnd.randint(-1, 1),
                       "cadence": a["cadence"] + rnd.randint(-2, 2) - (round(drift * 60) if k >= n - 2 else 0), "elevGainM": rnd.randint(0, 10)} for k in range(n)]
            rem = mi - n
            if rem > 0.05:
                splits.append({"distM": rem * M_PER_MI, "durSec": round(pace * 60 * rem), "avgHr": hr, "cadence": a["cadence"], "elevGainM": 1})
            det = {"splits": splits}
            if (today - d).days <= 40:
                det["track"] = mock_track(rnd, mi, pace, hr, drift)
                z = [0.05, 0.25, 0.45, 0.2, 0.05] if hr < 160 else [0.02, 0.1, 0.3, 0.4, 0.18]
                det["zones"] = [{"zone": i + 1, "sec": round(dur * f), "low": [96, 115, 134, 153, 172][i]} for i, f in enumerate(z)]
            c.put_detail(aid, det)
        if sets:
            c.put_detail(aid, {"sets": sets})

    # ---- activities: 180 days
    for i in range(180, -1, -1):
        d = today - timedelta(days=i)
        dow = d.weekday()
        progress = (180 - i) / 180  # slow fitness gain over the window
        if d == race_day:
            add(d, "run", "running", "Monterey Bay Half Marathon", 13.4, 13.3, hr=165, race=True)
            continue
        if race_day < d <= race_day + timedelta(days=7):
            continue  # post-race rest week
        if i == 0:
            continue  # today's workout not done yet
        if d >= plan_start:
            wk = (d - plan_start).days // 7 + 1
            prog = min(1.0, (d - plan_start).days / 84)
            if dow == 0 and rnd.random() > 0.1:
                add(d, "run", "running", "Easy Run + Strides", round(rnd.uniform(3.0, 4.0), 2), 13.2 - 0.9 * prog + rnd.uniform(-0.15, 0.15), hr=rnd.randint(144, 151))
            if dow == 3 and rnd.random() > 0.1:
                add(d, "run", "running", "Hill Sprints" if wk <= 4 else "VO2 Intervals", round(rnd.uniform(2.6, 3.6), 2), 12.2 - 0.6 * prog, hr=rnd.randint(150, 158))
            if dow == 5 and rnd.random() > 0.05:
                lr = min(9.5, 4.5 + 0.5 * (wk - 1)) * (0.75 if wk in (4, 8) else 1)
                add(d, "run", "running", "Long Run", round(lr, 2), 13.3 - 0.8 * prog + rnd.uniform(-0.1, 0.1), hr=rnd.randint(146, 151), drift=0.09 - 0.05 * prog)
            if dow == 2 and rnd.random() > 0.45:
                add(d, "cycle", "indoor_cycling", "Zone 2 Bike", dur_min=rnd.randint(40, 55), hr=rnd.randint(125, 140))
            if dow in (1, 4) and rnd.random() > 0.15:
                wkf = (d - plan_start).days / 7
                if dow == 1:
                    plan = [("Barbell Back Squat", 50 + 2.0 * wkf, 5), ("Bulgarian Split Squat", 10 + 0.7 * wkf, 8), ("Romanian Deadlift", 40 + 2.0 * wkf, 8), ("Single Leg Calf Raise", 8 + 0.5 * wkf, 12), ("Plank", 0, 1)]
                else:
                    plan = [("Step Up", 10 + 0.5 * wkf, 8), ("Hip Thrust", 40 + 2.5 * wkf, 10), ("Dumbbell Bench Press", 16 + 0.6 * wkf, 8), ("One Arm Dumbbell Row", 18 + 0.6 * wkf, 10)]
                sets = []
                for ex, kg, reps in plan:
                    for _ in range(4 if ex == "Barbell Back Squat" else 3):
                        sets.append({"exercise": ex, "reps": max(1, reps - rnd.randint(0, 1)) if reps > 1 else reps, "weightKg": round(kg, 1) or None, "durSec": 45})
                add(d, "strength", "strength_training", "Strength A" if dow == 1 else "Strength B", dur_min=rnd.randint(45, 55), hr=rnd.randint(105, 125), sets=sets)
            continue
        pre_race = d < race_day
        if dow == 1 and rnd.random() > 0.1:
            add(d, "run", "running", "Easy Run", round(rnd.uniform(2.8, 3.6), 2), 11.9 - 0.6 * progress + rnd.uniform(-0.2, 0.2), hr=rnd.randint(148, 158))
        if dow == 3 and rnd.random() > 0.15:
            name = rnd.choice(["Intervals 6x400m", "Tempo Run", "Easy Run"])
            add(d, "run", "running", name, round(rnd.uniform(2.9, 4.2), 2), 11.3 - 0.6 * progress + rnd.uniform(-0.2, 0.2), hr=rnd.randint(155, 168))
        if dow == 5 and rnd.random() > 0.1:
            mi = rnd.uniform(6, 11) if pre_race else rnd.uniform(3.1, 4.5)
            add(d, "run", "running", "Long Run", round(mi, 2), 12.1 - 0.6 * progress + rnd.uniform(-0.2, 0.3), hr=rnd.randint(155, 166))
        if dow == 6 and rnd.random() > 0.6:
            add(d, "walk", "walking", "Walk", round(rnd.uniform(1.5, 3), 2), 19.5, hr=rnd.randint(95, 110))
        # strength: last ~5 weeks, Mon + most Fridays, with progressive loads (kg)
        if False:  # the real account logged no strength before the plan
            wk = (36 - i) / 7
            if dow == 0:
                plan = [("Barbell Back Squat", 40 + 2.5 * wk, 8), ("Romanian Deadlift", 45 + 2.5 * wk, 8), ("Split Squat", 12 + wk, 10), ("Calf Raise", 0, 15)]
            else:
                plan = [("Bench Press", 30 + 1.25 * wk, 8), ("Bent Over Row", 30 + 1.25 * wk, 10), ("Lat Pulldown", 35 + wk, 10), ("Plank", 0, 1)]
            sets = []
            for ex, kg, reps in plan:
                for _ in range(3):
                    sets.append({"exercise": ex, "reps": reps - rnd.randint(0, 2) if reps > 1 else reps, "weightKg": round(kg, 1) or None, "durSec": 45})
            add(d, "strength", "strength_training", "Strength", dur_min=rnd.randint(40, 55), hr=rnd.randint(105, 125), sets=sets)
    c.put_activities(acts)

    # ---- daily records: 120 days, with a 3-day gap ~3 weeks ago
    gap = {today - timedelta(days=k) for k in (19, 20, 21)}
    for i in range(119, -1, -1):
        d = today - timedelta(days=i)
        if d in gap:
            continue
        progress = (119 - i) / 119
        day_acts = [a for a in acts.values() if a["date"] == d.isoformat()]
        ran = any(a["cat"] == "run" for a in day_acts)
        steps = int(rnd.gauss(6500, 1800)) + (6000 if ran else 0) + (25000 if d == race_day else 0)
        if i == 0:
            steps = int(steps * 0.45)  # day in progress
        sleep_sec = int(rnd.gauss(7.0, 0.7) * 3600)
        deep, rem = int(sleep_sec * rnd.uniform(0.13, 0.2)), int(sleep_sec * rnd.uniform(0.18, 0.25))
        bed_hour = rnd.choice([22, 23, 23, 23, 0])
        bed = (d - timedelta(days=1 if bed_hour >= 22 else 0))
        from datetime import datetime as _dt
        start_ms = int(_dt(bed.year, bed.month, bed.day, bed_hour, rnd.randint(0, 59)).timestamp() * 1000)
        rhr = round(rnd.gauss(58.5 - 2 * progress, 1.2))
        hrv = round(rnd.gauss(50 + 4 * progress, 5))
        rec = {
            "date": d.isoformat(), "steps": max(steps, 800), "stepGoal": 8000, "distanceM": steps * 0.75,
            "floors": round(rnd.uniform(2, 14), 1), "floorsGoal": 10, "activeKcal": int(steps * 0.045 + (300 if ran else 0)),
            "totalKcal": 1250 + int(steps * 0.045), "modMin": rnd.randint(0, 15) + (10 if ran else 0), "vigMin": 25 if ran else rnd.randint(0, 3),
            "intensityGoalWeekly": 150, "rhr": rhr, "stressAvg": rnd.randint(25, 45), "stressHighSec": rnd.randint(0, 60) * 60,
            "stressMedSec": rnd.randint(30, 120) * 60, "stressLowSec": rnd.randint(60, 240) * 60, "stressRestSec": rnd.randint(200, 400) * 60,
            "bbHigh": rnd.randint(60, 95), "bbLow": rnd.randint(5, 30), "bbNow": rnd.randint(20, 70), "bbWake": rnd.randint(55, 95),
            "bbCharged": rnd.randint(40, 80), "bbDrained": rnd.randint(40, 80),
            "sleep": {"totalSec": sleep_sec, "deepSec": deep, "remSec": rem, "lightSec": sleep_sec - deep - rem,
                      "awakeSec": rnd.randint(5, 40) * 60, "score": max(40, min(95, int(rnd.gauss(76, 8)))),
                      "start": start_ms, "end": start_ms + sleep_sec * 1000},
            "hrv": {"lastNight": hrv, "weeklyAvg": round(50 + 4 * progress), "status": "BALANCED" if hrv >= 47 else "UNBALANCED", "low": 47, "high": 60},
            "readiness": {"morning": {"score": rnd.randint(45, 85), "level": "MODERATE", "feedback": "GOOD_SLEEP_HISTORY"},
                          "latest": {"score": rnd.randint(30, 80), "level": "MODERATE", "feedback": "WELL_DONE"}},
            "fetchedAt": today.isoformat() + "T07:17",
        }
        if i == 0:
            rec["sleep"] = None  # mirrors the real account: last night didn't sync
            rec["readiness"]["morning"] = {"score": 68, "level": "MODERATE", "feedback": "GOOD_SLEEP_HISTORY"}
            rec["hrv"] = {"lastNight": 56, "weeklyAvg": 54, "status": "BALANCED", "low": 47, "high": 60}
        c.put_day(rec)

    # ---- fitness
    vo2 = {(today - timedelta(days=i)).isoformat(): round(41.6 + 1.2 * (119 - i) / 119 + rnd.uniform(-0.2, 0.2), 1) for i in range(119, -1, -7)}
    preds = {}
    for i in range(119, -1, -1):
        p = (119 - i) / 119
        preds[(today - timedelta(days=i)).isoformat()] = {"5K": int(1850 - 60 * p + rnd.randint(-6, 6)), "10K": int(3900 - 130 * p), "Half": int(9000 - 250 * p + rnd.randint(-10, 10)), "Marathon": int(19000 - 500 * p)}
    weight = {}
    d = plan_start
    while d <= today:
        if rnd.random() > 0.15:
            lb = 172 - 0.7 * (d - plan_start).days / 7 + rnd.uniform(-0.8, 0.8)
            weight[d.isoformat()] = {"kg": round(lb / 2.20462, 2), "bodyFat": None}
        d += timedelta(days=1)
    c.put_fitness({
        "vo2": vo2, "racePredictions": preds, "weight": weight,
        "prs": [{"typeId": 2, "label": "Mile", "value": 485.2, "isTime": True, "date": None},
                {"typeId": 3, "label": "5K", "value": 1618.5, "isTime": True, "date": None},
                {"typeId": 4, "label": "10K", "value": 3733.5, "isTime": True, "date": None},
                {"typeId": 5, "label": "Half Marathon", "value": 8326.6, "isTime": True, "date": None},
                {"typeId": 6, "label": "Marathon", "value": 19018.0, "isTime": True, "date": None},
                {"typeId": 7, "label": "Longest Run", "value": 42559.9, "isTime": False, "date": None},
                {"typeId": 12, "label": "Most Steps (day)", "value": 56333, "isTime": False, "date": None}],
        "trainingStatus": {"status": "MAINTAINING", "acuteLoad": 269, "chronicLoad": 240, "acwr": 1.1,
                           "loadBalance": {"aerobicLow": 380, "aerobicHigh": 420, "anaerobic": 60,
                                           "aerobicLowTarget": [300, 600], "aerobicHighTarget": [250, 500], "anaerobicTarget": [80, 250],
                                           "feedback": "ANAEROBIC_SHORTAGE"}},
        "endurance": {today.isoformat(): 5600},
        "updated": today.isoformat() + "T07:17",
    })
    return c


def sample_nutrition(today, seed=7):
    """Made-up Cronometer daily totals for previews: logs most days (not all),
    protein hovering around 130-165 g, plus a few weigh-ins trending down."""
    rnd = random.Random(seed)
    days, weight = {}, {}
    for i in range(40):
        d = today - timedelta(days=i)
        if i and rnd.random() < 0.3:
            continue  # "sometimes" logging: about 1 day in 3 is blank
        frac = 0.55 if i == 0 else 1.0  # today is only partly logged
        p = rnd.uniform(118, 168) * frac
        c = rnd.uniform(150, 240) * frac
        f = rnd.uniform(55, 85) * frac
        days[d.isoformat()] = {"protein": round(p, 1), "carbs": round(c, 1), "fat": round(f, 1),
                               "fiber": round(rnd.uniform(18, 34) * frac, 1), "kcal": round(p * 4 + c * 4 + f * 9)}
    for i in range(0, 40, 2):
        d = today - timedelta(days=i)
        lb = 172.4 + i * 0.06 + rnd.uniform(-0.8, 0.8)
        weight[d.isoformat()] = {"kg": round(lb / 2.20462, 2), "src": "cronometer"}
    return {"days": days, "weight": weight, "lastSync": today.isoformat(), "sample": True}


def sample_oura(cache, today, nights=24, both=10, seed=11):
    """Made-up Oura days on top of the mock Garmin cache: both devices worn for the first `both` nights, then
    the watch only for workouts. The ring reads resting HR about 4 lower and HRV about 6 higher, and it is off
    during lifts and the latest run."""
    from datetime import datetime
    rnd = random.Random(seed)
    acts = list(cache.activities().values())
    last_run = max((a["date"] for a in acts if a["cat"] == "run"), default=None)
    out = {}
    for i in range(nights - 1, -1, -1):
        d = today - timedelta(days=i)
        ds, g = d.isoformat(), cache.day(d) or {"date": d.isoformat()}
        mine = [a for a in acts if a["date"] == ds]
        sleep = int(rnd.gauss(7.2, 0.6) * 3600)
        deep, rem = int(sleep * 0.17), int(sleep * 0.22)
        bed = int((datetime(d.year, d.month, d.day) - datetime(1970, 1, 1)).total_seconds() * 1000) - rnd.randint(20, 100) * 60000
        off = []
        for a in mine:
            if a["cat"] == "strength" or (a["cat"] == "run" and ds == last_run):
                t0 = datetime.fromisoformat(f"{ds}T{a['start'].zfill(5)}")
                off.append([t0.isoformat(timespec="minutes"), (t0 + timedelta(seconds=a["durationSec"] + 600)).isoformat(timespec="minutes")])
        ringed_run = sum(a["cadence"] * a["movingSec"] / 60 for a in mine if a["cat"] == "run" and ds != last_run)
        steps = round(rnd.gauss(6900, 1300) * (0.4 if i == 0 else 1) + ringed_run)
        score = max(55, min(94, round(rnd.gauss(79, 7))))
        rhr = (g.get("rhr") or 57) - 4 + rnd.choice([-1, 0, 0, 1])
        hrv = ((g.get("hrv") or {}).get("lastNight") or 53) + 6 + rnd.randint(-2, 2)
        out[ds] = {"sleep": {"totalSec": sleep, "deepSec": deep, "remSec": rem, "lightSec": sleep - deep - rem,
                             "awakeSec": rnd.randint(15, 45) * 60, "start": bed, "end": bed + (sleep + 1800) * 1000},
                   "sleepScore": max(55, min(95, round(rnd.gauss(80, 6)))), "rhr": rhr, "hrv": hrv,
                   "readiness": {"score": score, "level": "OPTIMAL" if score >= 85 else "GOOD" if score >= 70 else "FAIR" if score >= 60 else "LOW"},
                   "steps": steps, "activeKcal": round(steps * 0.05), "distanceM": round(steps * 0.78), "nonWearSec": 3600 if off else 600,
                   "off": off, "tempC": round(rnd.gauss(0, 0.15), 2), "spo2": round(rnd.gauss(97.2, 0.5), 1),
                   "resilience": "adequate" if i > 11 else "solid", "cardioAge": 34 if i > 9 else 33 if i > 3 else 32, "stress": {"highSec": rnd.randint(1, 8) * 900, "recoverySec": rnd.randint(2, 9) * 900}}
        if i < nights - both:  # the watch now only sees the workouts
            w = [a for a in mine if a["cat"] == "run"]
            g.update({"steps": round(sum(a["cadence"] * a["movingSec"] / 60 for a in w)), "rhr": 62 if mine else None, "sleep": None, "hrv": None,
                      "readiness": None, "modMin": 10 if w else 0, "vigMin": 25 if w else 0, "floors": 1.0 if mine else None})
            cache.put_day(g)
    return {"days": out, "lastSync": today.isoformat(), "lastError": None, "sample": True}
