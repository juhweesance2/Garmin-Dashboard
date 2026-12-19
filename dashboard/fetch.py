"""Garmin -> data/ cache.

Every run refreshes the last few days (late watch syncs land there) and fills
up to BACKFILL_PER_RUN missing older days, so history builds up over a few
runs and survives API hiccups instead of being re-fetched every time.

The cache stores *normalized* records (a few hundred bytes per day), not raw
Garmin responses: raw sleep alone is ~50 KB/day, which would bloat the repo
fast. The normalizers below are the only place that knows Garmin field names.
"""
import json
import os
from datetime import date, datetime, timedelta

from .util import dig, num, rnd, safe_call, safe_method, parse_date, daterange, d_iso

HISTORY_DAYS = 120          # daily metrics window kept fresh
ACTIVITY_DAYS = 365         # first-run activity window (one call)
BACKFILL_PER_RUN = 60       # max missing days fetched per run (~5 calls/day)
REFRESH_DAYS = 3            # always re-fetch today + the 2 previous days
RUN_DETAIL_COUNT = 30       # recent runs that get splits
STRENGTH_DETAIL_COUNT = 30  # recent strength sessions that get exercise sets
TRACK_COUNT = 15            # recent runs that also get a GPS route, per-point stream and HR zones
TRACK_ROUTE_PTS = 160       # points kept per route (map)
TRACK_STREAM_PTS = 220      # points kept per stream (pace / HR / elevation charts)

# ---------------------------------------------------------------- normalizers


def norm_summary(raw):
    if not isinstance(raw, dict):
        return {}
    g = lambda k: num(raw.get(k))
    return {
        "steps": g("totalSteps"),
        "stepGoal": g("dailyStepGoal"),
        "distanceM": g("totalDistanceMeters"),
        "floors": round(raw["floorsAscended"], 1) if num(raw.get("floorsAscended")) is not None else None,
        "floorsGoal": g("userFloorsAscendedGoal"),
        "activeKcal": g("activeKilocalories"),
        "totalKcal": g("totalKilocalories"),
        "modMin": g("moderateIntensityMinutes"),
        "vigMin": g("vigorousIntensityMinutes"),
        "intensityGoalWeekly": g("intensityMinutesGoal"),
        "rhr": g("restingHeartRate"),
        "stressAvg": g("averageStressLevel") if (g("averageStressLevel") or -1) >= 0 else None,
        "stressHighSec": g("highStressDuration"),
        "stressMedSec": g("mediumStressDuration"),
        "stressLowSec": g("lowStressDuration"),
        "stressRestSec": g("restStressDuration"),
        "bbHigh": g("bodyBatteryHighestValue"),
        "bbLow": g("bodyBatteryLowestValue"),
        "bbNow": g("bodyBatteryMostRecentValue"),
        "bbWake": g("bodyBatteryAtWakeTime"),
        "bbCharged": g("bodyBatteryChargedValue"),
        "bbDrained": g("bodyBatteryDrainedValue"),
    }


def norm_sleep(raw):
    dto = dig(raw, "dailySleepDTO")
    if not isinstance(dto, dict):
        return None
    total = num(dto.get("sleepTimeSeconds"))
    if not total:
        return None
    return {
        "totalSec": total,
        "deepSec": num(dto.get("deepSleepSeconds")),
        "lightSec": num(dto.get("lightSleepSeconds")),
        "remSec": num(dto.get("remSleepSeconds")),
        "awakeSec": num(dto.get("awakeSleepSeconds")),
        "score": num(dig(dto, "sleepScores", "overall", "value")),
        "start": num(dto.get("sleepStartTimestampLocal")),
        "end": num(dto.get("sleepEndTimestampLocal")),
    }


def norm_hrv(raw):
    s = dig(raw, "hrvSummary")
    if not isinstance(s, dict):
        return None
    last = num(s.get("lastNightAvg"))
    if last is None:
        return None
    status = s.get("status")
    return {
        "lastNight": last,
        "weeklyAvg": num(s.get("weeklyAvg")),
        "status": None if status in (None, "NONE") else status,
        "low": num(dig(s, "baseline", "balancedLow")),
        "high": num(dig(s, "baseline", "balancedUpper")),
    }


def norm_readiness(raw):
    items = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
    items = [i for i in items if isinstance(i, dict) and num(i.get("score")) is not None]
    if not items:
        return None

    def pick(i):
        return {"score": i.get("score"), "level": i.get("level"), "feedback": i.get("feedbackShort") or i.get("feedback")}
    # Garmin returns several snapshots per day, newest first; the morning one is
    # the one tagged AFTER_WAKEUP_RESET (falls back to the oldest snapshot).
    morning = next((i for i in items if i.get("inputContext") == "AFTER_WAKEUP_RESET" or i.get("context") == "AFTER_WAKEUP_RESET"), items[-1])
    return {"morning": pick(morning), "latest": pick(items[0])}


STRENGTH_KEYS = ("strength", "weight", "hiit", "pilates", "yoga", "fitness_equipment", "indoor_cardio")


def activity_category(type_key):
    t = (type_key or "").lower()
    if "run" in t:
        return "run"
    if any(k in t for k in ("strength", "weight")):
        return "strength"
    if "climb" in t or "boulder" in t:
        return "climb"
    if any(k in t for k in ("hiit", "cardio", "calisthenic", "bodyweight", "pilates", "yoga", "mobility")):
        return "cardio"
    if "walk" in t or "hik" in t:
        return "walk"
    if "cycl" in t or "bik" in t or "ride" in t:
        return "cycle"
    return "other"


def norm_activity(a):
    if not isinstance(a, dict) or not a.get("activityId"):
        return None
    d = parse_date(a.get("startTimeLocal"))
    if not d:
        return None
    type_key = dig(a, "activityType", "typeKey", default="other")
    g = lambda k: num(a.get(k))
    return {
        "id": a["activityId"],
        "date": d.isoformat(),
        "start": str(a.get("startTimeLocal"))[11:16],
        "name": a.get("activityName") or type_key.replace("_", " ").title(),
        "typeKey": type_key,
        "cat": activity_category(type_key),
        "durationSec": g("duration"),
        "movingSec": g("movingDuration"),
        "distanceM": g("distance"),
        "kcal": g("calories"),
        "avgHr": g("averageHR"),
        "maxHr": g("maxHR"),
        "aerobicTE": g("aerobicTrainingEffect"),
        "anaerobicTE": g("anaerobicTrainingEffect"),
        "load": g("activityTrainingLoad"),
        "cadence": g("averageRunningCadenceInStepsPerMinute"),
        "elevGainM": g("elevationGain"),
        "sets": g("activeSets") or g("totalSets"),
        "reps": g("totalReps"),
        "modMin": g("moderateIntensityMinutes"),
        "vigMin": g("vigorousIntensityMinutes"),
        "isRace": dig(a, "eventType", "typeKey") == "race",
        "pr": bool(a.get("pr")),
    }


def norm_splits(raw):
    laps = dig(raw, "lapDTOs", default=[]) or []
    out = []
    for lap in laps:
        dist, dur = num(lap.get("distance")), num(lap.get("duration"))
        out.append({
            "distM": dist, "durSec": dur,
            "avgHr": num(lap.get("averageHR")),
            "cadence": num(lap.get("averageRunningCadenceInStepsPerMinute")),
            "elevGainM": num(lap.get("elevationGain")),
        })
    return out


def _thin(pts, n):
    if len(pts) <= n:
        return pts
    step = (len(pts) - 1) / (n - 1)
    return [pts[round(i * step)] for i in range(n)]


def norm_track(raw):
    """get_activity_details -> {route:[[lat,lon]], stream:[[mi, sec, hr, elevM]]}; {} when Garmin has none.

    Reads the metricDescriptors / activityDetailMetrics table (the same source v19 used),
    falling back to geoPolylineDTO for the route.
    """
    out = {}
    if not isinstance(raw, dict):
        return out
    desc = dig(raw, "metricDescriptors") or []
    rows = dig(raw, "activityDetailMetrics") or []
    idx = {}
    for d in desc:
        if isinstance(d, dict) and d.get("metricsIndex") is not None:
            k = str(d.get("key", ""))
            idx.setdefault(k, d["metricsIndex"])
    def col(*names):
        for n in names:
            if n in idx:
                return idx[n]
        return None
    i_lat, i_lon = col("directLatitude"), col("directLongitude")
    i_d, i_t = col("sumDistance"), col("sumElapsedDuration", "sumDuration")
    i_hr, i_el = col("directHeartRate"), col("directElevation")
    fuzzy = lambda word: next((i for k, i in idx.items() if word in k.lower()), None)
    ts_ms = False
    if i_d is None:
        i_d = fuzzy("distance")
    if i_t is None:
        i_t = fuzzy("duration")
    if i_t is None:
        i_t, ts_ms = fuzzy("timestamp"), True
    if i_hr is None:
        i_hr = fuzzy("heartrate")
    if i_el is None:
        i_el = fuzzy("elevation")
    route, stream = [], []
    for r in rows:
        v = r.get("metrics") if isinstance(r, dict) else None
        if not isinstance(v, list):
            continue
        g = lambda i: v[i] if i is not None and i < len(v) and isinstance(v[i], (int, float)) else None
        lat, lon = g(i_lat), g(i_lon)
        if lat is not None and lon is not None and (lat or lon):
            route.append([round(lat, 5), round(lon, 5)])
        dm, t = g(i_d), g(i_t)
        if dm is not None and t is not None:
            hr, el = g(i_hr), g(i_el)
            stream.append([round(dm / 1609.344, 3), round(t), round(hr) if hr else None, round(el, 1) if el is not None else None])
    if len(route) < 2:
        poly = dig(raw, "geoPolylineDTO", "polyline") or []
        route = [[round(p["lat"], 5), round(p["lon"], 5)] for p in poly if isinstance(p, dict) and isinstance(p.get("lat"), (int, float)) and isinstance(p.get("lon"), (int, float))]
    if len(route) >= 2:
        out["route"] = _thin(route, TRACK_ROUTE_PTS)
    if len(stream) >= 8:
        stream.sort(key=lambda x: x[1])
        if ts_ms:
            t0 = stream[0][1]
            stream = [[d, round((t - t0) / 1000), h, e] for d, t, h, e in stream]
        out["stream"] = _thin(stream, TRACK_STREAM_PTS)
    return out


def norm_hr_zones(raw):
    if not isinstance(raw, list):
        return None
    z = [{"zone": num(x.get("zoneNumber")), "sec": num(x.get("secsInZone")) or 0, "low": num(x.get("zoneLowBoundary"))}
         for x in raw if isinstance(x, dict) and x.get("zoneNumber") is not None]
    return sorted(z, key=lambda x: x["zone"]) or None


def norm_sets(raw):
    sets = dig(raw, "exerciseSets", default=[]) or []
    out = []
    for s in sets:
        if s.get("setType") not in (None, "ACTIVE"):
            continue
        ex = (s.get("exercises") or [{}])
        ex = max(ex, key=lambda e: e.get("probability") or 0) if ex else {}
        name = ex.get("name") or ex.get("category") or "Exercise"
        w = num(s.get("weight"))
        out.append({
            "exercise": str(name).replace("_", " ").title(),
            "reps": num(s.get("repetitionCount")),
            "weightKg": round(w / 1000, 1) if w else None,  # Garmin reports grams
            "durSec": num(s.get("duration")),
        })
    return out


def fetch_shoes(client):
    """Active running shoes with their Garmin mileage (Gear in Garmin Connect). None if the calls fail."""
    prof = dig(safe_method(client, "get_device_last_used"), "userProfileNumber")
    raw = safe_method(client, "get_gear", prof) if prof else None
    if not isinstance(raw, list):
        return None
    out = []
    for g in raw:
        if (g.get("gearTypeName") or "").lower() != "shoes" or (g.get("gearStatusName") or "active").lower() != "active":
            continue
        st = safe_method(client, "get_gear_stats", g.get("uuid")) or {}
        out.append({"name": g.get("displayName") or g.get("customMakeModel") or "Shoes",
                    "model": g.get("customMakeModel"), "since": (g.get("dateBegin") or "")[:10] or None,
                    "km": rnd((num(st.get("totalDistance")) or 0) / 1000, 1), "runs": num(st.get("totalActivities")),
                    "maxKm": rnd((num(g.get("maximumMeters")) or 0) / 1000, 1) or None})
    return sorted(out, key=lambda x: -(x["km"] or 0))


PR_TYPES = {1: "1K", 2: "Mile", 3: "5K", 4: "10K", 5: "Half Marathon", 6: "Marathon", 7: "Longest Run",
            8: "Longest Ride", 12: "Most Steps (day)", 13: "Most Steps (week)", 14: "Most Steps (month)",
            15: "Longest Daily Goal Streak"}
PR_IS_TIME = {1, 2, 3, 4, 5, 6}


def norm_prs(raw):
    items = raw if isinstance(raw, list) else dig(raw, "personalRecords", default=[]) or []
    out = []
    for p in items:
        tid = p.get("typeId") if "typeId" in p else p.get("type_id")
        if tid not in PR_TYPES:
            continue
        val = num(p.get("value")) if num(p.get("value")) is not None else num(p.get("raw_value"))
        if val is None:
            continue
        when = None
        for k in ("prStartTimeGmtFormatted", "actStartDateTimeInGMTFormatted", "prStartTimeLocalFormatted"):
            if p.get(k):
                when = str(p[k])[:10]
                break
        if not when and num(p.get("prStartTimeGmt")):
            when = datetime.utcfromtimestamp(p["prStartTimeGmt"] / 1000).date().isoformat()
        out.append({"typeId": tid, "label": PR_TYPES[tid], "value": val, "isTime": tid in PR_IS_TIME,
                    "date": when, "activityId": p.get("activityId") or p.get("activity_id")})
    return out


def norm_race_predictions(raw):
    if isinstance(raw, list):
        raw = raw[-1] if raw else None
    if not isinstance(raw, dict):
        return None
    out = {k: num(raw.get(f)) for k, f in (("5K", "time5K"), ("10K", "time10K"), ("Half", "timeHalfMarathon"), ("Marathon", "timeMarathon"))}
    return out if any(out.values()) else None


def norm_vo2(raw):
    item = raw[0] if isinstance(raw, list) and raw else raw
    return num(dig(item, "generic", "vo2MaxPreciseValue")) or num(dig(item, "generic", "vo2MaxValue"))


def norm_training_status(raw):
    if not isinstance(raw, dict):
        return None
    latest = dig(raw, "mostRecentTrainingStatus", "latestTrainingStatusData", default={}) or {}
    dev = next(iter(latest.values()), {}) if isinstance(latest, dict) and latest else {}
    bal_map = dig(raw, "mostRecentTrainingLoadBalance", "metricsTrainingLoadBalanceDTOMap", default={}) or {}
    bal = next(iter(bal_map.values()), {}) if isinstance(bal_map, dict) and bal_map else {}
    acute = dig(dev, "acuteTrainingLoadDTO", default={}) or {}
    out = {
        "status": dev.get("trainingStatusFeedbackPhrase") or dev.get("trainingStatus"),
        "acuteLoad": num(acute.get("dailyTrainingLoadAcute")),
        "chronicLoad": num(acute.get("dailyTrainingLoadChronic")),
        "acwr": num(acute.get("dailyAcuteChronicWorkloadRatio")),
        "loadBalance": None,
    }
    if bal:
        out["loadBalance"] = {
            "aerobicLow": num(bal.get("monthlyLoadAerobicLow")),
            "aerobicHigh": num(bal.get("monthlyLoadAerobicHigh")),
            "anaerobic": num(bal.get("monthlyLoadAnaerobic")),
            "aerobicLowTarget": [num(bal.get("monthlyLoadAerobicLowTargetMin")), num(bal.get("monthlyLoadAerobicLowTargetMax"))],
            "aerobicHighTarget": [num(bal.get("monthlyLoadAerobicHighTargetMin")), num(bal.get("monthlyLoadAerobicHighTargetMax"))],
            "anaerobicTarget": [num(bal.get("monthlyLoadAnaerobicTargetMin")), num(bal.get("monthlyLoadAnaerobicTargetMax"))],
            "feedback": bal.get("trainingBalanceFeedbackPhrase"),
        }
    return out if any(v is not None for v in out.values()) else None


def norm_weights(raw):
    out = {}
    for w in dig(raw, "dateWeightList", default=[]) or []:
        d = w.get("calendarDate") or (datetime.utcfromtimestamp(w["date"] / 1000).date().isoformat() if num(w.get("date")) else None)
        kg = num(w.get("weight"))
        if d and kg:
            out[str(d)[:10]] = {"kg": round(kg / 1000, 2), "bodyFat": num(w.get("bodyFat"))}
    return out

# ---------------------------------------------------------------- cache io


class Cache:
    def __init__(self, root="data"):
        self.root = root
        os.makedirs(os.path.join(root, "daily"), exist_ok=True)
        os.makedirs(os.path.join(root, "details"), exist_ok=True)

    def _read(self, rel, default):
        p = os.path.join(self.root, rel)
        try:
            with open(p) as f:
                return json.load(f)
        except Exception:
            return default

    def _write(self, rel, obj):
        p = os.path.join(self.root, rel)
        with open(p, "w") as f:
            json.dump(obj, f, indent=1, sort_keys=True)

    def day(self, d):
        return self._read(f"daily/{d_iso(d)}.json", None)

    def put_day(self, rec):
        self._write(f"daily/{rec['date']}.json", rec)

    def days(self, start, end):
        return [r for r in (self.day(d) for d in daterange(start, end)) if r]

    def activities(self):
        return self._read("activities.json", {})

    def put_activities(self, acts):
        self._write("activities.json", acts)

    def detail(self, aid):
        return self._read(f"details/{aid}.json", None)

    def put_detail(self, aid, obj):
        self._write(f"details/{aid}.json", obj)

    def fitness(self):
        return self._read("fitness.json", {})

    def put_fitness(self, obj):
        self._write("fitness.json", obj)

# ---------------------------------------------------------------- fetch


def fetch_day(client, d):
    ds = d.isoformat()
    rec = {"date": ds}
    rec.update(norm_summary(safe_call(client.get_user_summary, ds)))
    rec["sleep"] = norm_sleep(safe_call(client.get_sleep_data, ds))
    rec["hrv"] = norm_hrv(safe_method(client, "get_hrv_data", ds))
    rec["readiness"] = norm_readiness(safe_method(client, "get_training_readiness", ds))
    rec["fetchedAt"] = datetime.now().isoformat(timespec="minutes")
    return rec


def has_data(rec):
    return any(v is not None for k, v in rec.items() if k not in ("date", "fetchedAt"))


def refresh(client, cache, today=None):
    today = today or date.today()
    # ---- daily records
    start = today - timedelta(days=HISTORY_DAYS - 1)
    must = [today - timedelta(days=i) for i in range(REFRESH_DAYS)]
    missing = [d for d in daterange(start, today - timedelta(days=REFRESH_DAYS)) if cache.day(d) is None]
    missing = sorted(missing, reverse=True)[:BACKFILL_PER_RUN]  # newest gaps first
    saved = empty = 0
    for i, d in enumerate(must + missing):
        rec, old = fetch_day(client, d), cache.day(d)
        if not has_data(rec):
            empty += 1
            # all-empty usually means rate limiting or an outage: don't cache a blank
            # day (it would never be re-fetched) and stop hammering the API
            if empty >= 5 and empty == i + 1:
                print("daily: Garmin returned nothing for 5 days in a row; stopping backfill for this run")
                break
            continue
        if old:  # keep values a flaky call didn't return this time
            for k, v in old.items():
                if rec.get(k) is None and v is not None:
                    rec[k] = v
        cache.put_day(rec)
        saved += 1
    print(f"daily: saved {saved} days ({len(must)} recent + up to {len(missing)} backfill), {empty} came back empty")
    from .util import FAILS
    if FAILS:
        print("endpoint failures:", ", ".join(f"{k}×{v}" for k, v in sorted(FAILS.items())))

    # ---- activities (all types)
    acts = cache.activities()
    window = ACTIVITY_DAYS if not acts else 21
    a_start = today - timedelta(days=window)
    raw = safe_method(client, "get_activities_by_date", a_start.isoformat(), today.isoformat())
    if raw is not None:
        fresh = {str(a["id"]): a for a in (norm_activity(x) for x in raw) if a}
        # drop cached activities inside the refreshed window that Garmin no longer has (deleted)
        acts = {k: v for k, v in acts.items() if v["date"] < a_start.isoformat()}
        acts.update(fresh)
        cache.put_activities(acts)
    print(f"activities: {len(acts)} cached")

    # ---- per-activity detail, cached forever once fetched
    by_recent = sorted(acts.values(), key=lambda a: (a["date"], a["start"]), reverse=True)
    for a in [a for a in by_recent if a["cat"] == "run"][:RUN_DETAIL_COUNT]:
        if cache.detail(a["id"]) is None:
            sp = safe_call(client.get_activity_splits, a["id"])
            if sp is not None:
                cache.put_detail(a["id"], {"splits": norm_splits(sp)})
    # routes + streams for the newest runs: one extra call pair per run, once ever ("track" marks it tried)
    for a in [a for a in by_recent if a["cat"] == "run"][:TRACK_COUNT]:
        det = cache.detail(a["id"])
        if det is None or "track" in det:
            continue
        raw = safe_method(client, "get_activity_details", a["id"], maxchart=2000, maxpoly=4000)
        if raw is None:
            continue  # call failed: try again next run
        det["track"] = norm_track(raw)
        zones = norm_hr_zones(safe_method(client, "get_activity_hr_in_timezones", a["id"]))
        if zones:
            det["zones"] = zones
        cache.put_detail(a["id"], det)
    for a in [a for a in by_recent if a["cat"] == "strength"][:STRENGTH_DETAIL_COUNT]:
        if cache.detail(a["id"]) is None:
            st = safe_method(client, "get_activity_exercise_sets", a["id"])
            if st is not None:
                cache.put_detail(a["id"], {"sets": norm_sets(st)})

    # ---- fitness snapshot + slow-moving histories
    fit = cache.fitness()
    vo2 = fit.get("vo2", {})
    vo2_days = [today - timedelta(days=i) for i in range(3)]
    if len(vo2) < 4:  # first run: sample the last ~120 days weekly (range endpoint is flaky past ~60 days)
        vo2_days += [today - timedelta(days=i) for i in range(7, HISTORY_DAYS, 7)]
    for d in vo2_days:
        v = norm_vo2(safe_call(client.get_max_metrics, d.isoformat()))
        if v:
            vo2[d.isoformat()] = v
    fit["vo2"] = vo2

    rp = norm_race_predictions(safe_method(client, "get_race_predictions"))
    if rp:
        fit.setdefault("racePredictions", {})[today.isoformat()] = rp
    prs = safe_method(client, "get_personal_record")
    if prs is not None:
        fit["prs"] = norm_prs(prs)
    ts = norm_training_status(safe_method(client, "get_training_status", today.isoformat()))
    if ts:
        fit["trainingStatus"] = ts
    end = safe_method(client, "get_endurance_score", (today - timedelta(days=27)).isoformat(), today.isoformat())
    es = num(dig(end, "overallScore")) or num(dig(end, "avg"))
    if es:
        fit.setdefault("endurance", {})[today.isoformat()] = es
    w = norm_weights(safe_method(client, "get_body_composition", (today - timedelta(days=HISTORY_DAYS)).isoformat(), today.isoformat()))
    if w:
        fit.setdefault("weight", {}).update(w)
    gear = fetch_shoes(client)
    if gear is not None:
        fit["gear"] = gear
    fit["updated"] = datetime.now().isoformat(timespec="minutes")
    cache.put_fitness(fit)
    print("fitness: vo2 points", len(vo2), "| PRs", len(fit.get("prs", [])), "| weigh-ins", len(fit.get("weight", {})))
