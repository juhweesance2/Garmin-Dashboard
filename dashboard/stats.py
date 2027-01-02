"""Cache -> dashboard payload. All math lives here; the page only renders.

Every metric is a function metric(ctx, as_of, window_days) so the same code
gives "today", "4 weeks ago", a 12-week sparkline, and a goal baseline, and
every module degrades to None (an honest empty state) when data is missing.
"""
import re
import math
import statistics
from datetime import date, datetime, timedelta

from .devices import Devices, PAIRS_NEEDED, RANGE_NIGHTS, SCALED
from .util import mean, num, parse_date, week_start, daterange, rnd

KG_TO_LB = 2.20462
M_PER_MI = 1609.344
DOW = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
CATS = ("run", "strength", "walk", "cycle", "climb", "cardio", "other")


class Ctx:
    def __init__(self, days, activities, details, fitness, manual, plan, today, oura=None):
        self.today = today
        from .fetch import activity_category  # re-categorise cached activities when new categories are added
        for a in activities:
            if a.get("typeKey"):
                a["cat"] = activity_category(a["typeKey"])
        self.dev = Devices(days, activities, oura, today)  # Garmin alone until there is an Oura night
        self.days = self.dev.days
        self.acts = sorted(activities, key=lambda a: (a["date"], a.get("start") or ""), reverse=True)
        self.details = details
        self.fit = fitness or {}
        self.manual = manual or {}
        self.plan = plan or {}
        self.nut = {}  # Cronometer cache (data/nutrition.json), set by __main__
        # manual check-offs (e.g. a lift done without the watch) count as sessions
        self.manual_sessions = []
        for d, logs in (self.manual.get("manualLogs") or {}).items():
            for l in logs or []:
                if isinstance(l, dict) and l.get("cat"):
                    self.manual_sessions.append({"date": d, "cat": l["cat"], "title": l.get("title") or l["cat"].title(), "manual": True})
        name_sets(self.details, self.manual.get("setNames") or {})
        # "Log today" entries: morning weight fills days Garmin/Cronometer have no weigh-in for
        self.daily_log = self.manual.get("dailyLog") or {}
        for d, l in self.daily_log.items():
            if isinstance(l, dict) and num(l.get("weightLb")):
                self.fit.setdefault("weight", {}).setdefault(d, {"kg": l["weightLb"] / KG_TO_LB, "source": "log"})

    def day(self, d):
        return self.days.get(d.isoformat() if isinstance(d, date) else d)

    def day_vals(self, key, start, end, sub=None):
        out = []
        for d in daterange(start, end):
            r = self.day(d)
            if not r:
                continue
            v = r.get(key)
            if sub:
                v = (v or {}).get(sub) if isinstance(v, dict) else None
            if num(v) is not None:
                out.append(v)
        return out

    def readings(self, key, start, end, scale=None):
        """Resting HR ("rhr") or HRV ("hrv") on one device's scale, so two devices are never averaged together."""
        if not self.dev.active:
            return self.day_vals("rhr", start, end) if key == "rhr" else self.day_vals("hrv", start, end, sub="lastNight")
        scale = scale or self.dev.scale[key]
        return [v for v in (self.dev.reading(self.day(d), key, scale) for d in daterange(start, end)) if num(v) is not None]

    def like_today(self, key, what, start, end, sub=None):
        """Values from the same device as today's, for "vs your average" lines on numbers the devices score differently."""
        src = self.dev.src(self.day(self.today), what)
        return [v for d in daterange(start, end) if self.dev.src(self.day(d), what) == src
                for v in self.day_vals(key, d, d, sub=sub)]

    def acts_in(self, start, end, cat=None):
        s, e = start.isoformat(), end.isoformat()
        return [a for a in self.acts if s <= a["date"] <= e and (cat is None or a["cat"] == cat)]

    def sessions_in(self, start, end, cat):
        s, e = start.isoformat(), end.isoformat()
        garmin = self.acts_in(start, end, cat)
        manual_dates = {m["date"] for m in self.manual_sessions if m["cat"] == cat and s <= m["date"] <= e}
        garmin_dates = {a["date"] for a in garmin}
        return len(garmin) + len(manual_dates - garmin_dates)

# ------------------------------------------------------------------ helpers

UNKNOWN_EX = {"Unknown", "Exercise", ""}


def name_sets(details, overrides):
    """Garmin labels sets it couldn't recognise "Unknown". Your own names (manual_data.json
    setNames = {"<activity id>": {"<set index>": "Squat"}}) fill those in, until the set is named
    in Garmin Connect, which then wins; otherwise the set takes the name of the next named set in
    the session (else the previous one) and is marked as a guess, so it counts toward volume but
    never toward the 1-rep-max progression."""
    for aid, det in details.items():
        sets = det.get("sets") or []
        ov = overrides.get(str(aid)) or {}
        for i, st in enumerate(sets):
            st.pop("guessed", None)
            st["raw"] = st.get("raw") or st.get("exercise")
            if st["raw"] not in UNKNOWN_EX:
                continue
            if ov.get(str(i)):
                st["exercise"], st["named"] = ov[str(i)], True
            else:
                nxt = next((x.get("raw") or x.get("exercise") for x in sets[i + 1:] if (x.get("raw") or x.get("exercise")) not in UNKNOWN_EX), None)
                prv = next((x["exercise"] for x in reversed(sets[:i]) if x.get("raw") not in UNKNOWN_EX), None)
                st["exercise"] = nxt or prv or "Unnamed set"
                st["guessed"] = True


def run_pace(a):
    if not a.get("distanceM") or not a.get("durationSec") or a["distanceM"] < 400:
        return None
    return (a.get("movingSec") or a["durationSec"]) / 60 / (a["distanceM"] / M_PER_MI)  # min/mi


def e1rm(weight, reps):
    if not weight or not reps or reps > 12:
        return None
    return weight * (1 + reps / 30)  # Epley


def strength_sessions(ctx):
    """[{date, id, sets:[...], volumeKg, byExercise:{name:{bestE1rm, volume, reps, topKg}}}]"""
    out = []
    for a in ctx.acts:
        if a["cat"] != "strength":
            continue
        det = ctx.details.get(str(a["id"])) or {}
        sets = det.get("sets") or []
        byx = {}
        vol = 0.0
        for s in sets:
            w, r = s.get("weightKg") or 0, s.get("reps") or 0
            x = byx.setdefault(s["exercise"], {"bestE1rm": None, "volume": 0.0, "reps": 0, "topKg": None, "sets": 0})
            x["sets"] += 1
            x["reps"] += r
            x["volume"] += w * r
            vol += w * r
            if s.get("guessed"):
                continue  # counts toward volume, but a guess never sets a lift's 1RM
            if w:
                x["topKg"] = max(x["topKg"] or 0, w)
            est = e1rm(w, r)
            if est:
                x["bestE1rm"] = max(x["bestE1rm"] or 0, est)
        out.append({"date": a["date"], "id": a["id"], "sets": sets, "volumeKg": vol, "byExercise": byx})
    return out

# ------------------------------------------------------------------ metrics
# Each: (ctx, as_of: date, window: int days) -> value | None


def _win(as_of, window):
    return as_of - timedelta(days=window - 1), as_of


def m_steps(ctx, as_of, w=7):
    return mean(ctx.day_vals("steps", *_win(as_of, w)))


def m_sleep_h(ctx, as_of, w=7):
    v = mean(ctx.day_vals("sleep", *_win(as_of, w), sub="totalSec"))
    return v / 3600 if v else None


def m_sleep_score(ctx, as_of, w=7):
    return mean(ctx.day_vals("sleep", *_win(as_of, w), sub="score"))


def m_rhr(ctx, as_of, w=7):
    return mean(ctx.readings("rhr", *_win(as_of, w)))


def m_hrv(ctx, as_of, w=7):
    return mean(ctx.readings("hrv", *_win(as_of, w)))


def m_stress(ctx, as_of, w=7):
    return mean(ctx.day_vals("stressAvg", *_win(as_of, w)))


def m_intensity_week(ctx, as_of, w=28):
    s, e = _win(as_of, w)
    tot = [(r.get("modMin") or 0) + 2 * (r.get("vigMin") or 0) for r in (ctx.day(d) for d in daterange(s, e)) if r]
    return sum(tot) / (w / 7) if tot else None


def m_runs_week(ctx, as_of, w=28):
    return ctx.sessions_in(*_win(as_of, w), "run") / (w / 7) if ctx.acts else None


def m_run_mi_week(ctx, as_of, w=28):
    runs = ctx.acts_in(*_win(as_of, w), "run")
    return sum((a.get("distanceM") or 0) for a in runs) / M_PER_MI / (w / 7) if ctx.acts else None


def m_strength_week(ctx, as_of, w=28):
    return ctx.sessions_in(*_win(as_of, w), "strength") / (w / 7) if (ctx.acts or ctx.manual_sessions) else None


def m_strength_volume_week(ctx, as_of, w=28):
    s, e = (d.isoformat() for d in _win(as_of, w))
    ss = [x for x in strength_sessions(ctx) if s <= x["date"] <= e]
    if not any(x["volumeKg"] for x in strength_sessions(ctx)):
        return None  # no weighted sets ever logged -> no data, not zero
    return sum(x["volumeKg"] for x in ss) * KG_TO_LB / (w / 7)


def m_run_pace(ctx, as_of, w=28):
    runs = [a for a in ctx.acts_in(*_win(as_of, w), "run") if (a.get("distanceM") or 0) >= 2 * M_PER_MI]
    return mean([run_pace(a) for a in runs])


def m_cadence(ctx, as_of, w=28):
    return mean([a.get("cadence") for a in ctx.acts_in(*_win(as_of, w), "run") if (a.get("distanceM") or 0) >= M_PER_MI])


def m_efficiency(ctx, as_of, w=28):
    """Meters covered per heartbeat on steady runs (higher = fitter at the same effort)."""
    vals = []
    for a in ctx.acts_in(*_win(as_of, w), "run"):
        if (a.get("distanceM") or 0) < 1.5 * M_PER_MI or not a.get("avgHr") or a.get("isRace"):
            continue
        mins = (a.get("movingSec") or a["durationSec"]) / 60
        vals.append(a["distanceM"] / (mins * a["avgHr"]))
    return mean(vals)


Z2_MAX_HR = 152


def _long_runs(ctx, as_of, w=21, min_mi=4.0):
    return [a for a in ctx.acts_in(*_win(as_of, w), "run")
            if (a.get("distanceM") or 0) >= min_mi * M_PER_MI and not a.get("isRace")]


def m_long_run(ctx, as_of, w=21):
    runs = [a for a in ctx.acts_in(*_win(as_of, w or 21), "run") if not a.get("isRace")]
    return max(((a.get("distanceM") or 0) / M_PER_MI for a in runs), default=None) if ctx.acts else None


def _mile_laps(ctx, a):
    sp = (ctx.details.get(str(a["id"])) or {}).get("splits") or []
    return [l for l in sp if l.get("distM") and l["distM"] >= 0.9 * M_PER_MI and l.get("durSec") and l.get("avgHr")]


def drift_pct(laps):
    """Pace:HR decoupling between the first and last third of a run, in %."""
    if len(laps) < 4:
        return None
    k = max(1, len(laps) // 3)

    def ef(ls):
        return sum(l["distM"] for l in ls) / sum(l["durSec"] for l in ls) / mean([l["avgHr"] for l in ls])
    a, b = ef(laps[:k]), ef(laps[-k:])
    return (a - b) / a * 100


def m_hr_drift(ctx, as_of, w=21):
    for a in _long_runs(ctx, as_of, w or 21):  # newest first
        d = drift_pct(_mile_laps(ctx, a))
        if d is not None:
            return max(d, 0.0)
    return None


def m_late_cadence(ctx, as_of, w=21):
    for a in _long_runs(ctx, as_of, w or 21):
        laps = [l for l in _mile_laps(ctx, a) if l.get("cadence")]
        if len(laps) >= 4:
            return mean([l["cadence"] for l in laps[-2:]])
    return None


def m_pace_hr150(ctx, as_of, w=28, hr=150):
    """Average pace of steady runs whose average HR was within 5 bpm of 150.

    A regression across all runs was tried and rejected: run-to-run noise (GPS,
    wrist HR, walk breaks) gave a flat slope that read as 'already at 12:00'.
    Needs at least 2 qualifying runs in the window, otherwise no value.
    """
    pts = [run_pace(a) for a in ctx.acts_in(*_win(as_of, w or 28), "run")
           if not a.get("isRace") and a.get("avgHr") and abs(a["avgHr"] - hr) <= 5 and run_pace(a)
           and (a.get("distanceM") or 0) >= 1.5 * M_PER_MI]
    return mean(pts) if len(pts) >= 2 else None


def m_z2_share(ctx, as_of, w=14):
    runs = [a for a in ctx.acts_in(*_win(as_of, w or 14), "run") if a.get("avgHr") and a.get("distanceM")]
    tot = sum(a["distanceM"] for a in runs)
    return sum(a["distanceM"] for a in runs if a["avgHr"] <= Z2_MAX_HR) / tot if tot else None


def _latest_on_or_before(series, as_of, max_age=45):
    best = None
    for k, v in series.items():
        d = parse_date(k)
        if d and d <= as_of and (as_of - d).days <= max_age and (best is None or d > best[0]):
            best = (d, v)
    return best[1] if best else None


def m_vo2(ctx, as_of, w=None):
    return _latest_on_or_before(ctx.fit.get("vo2", {}), as_of)


def _pred(key):
    def f(ctx, as_of, w=None):
        p = _latest_on_or_before(ctx.fit.get("racePredictions", {}), as_of, 14)
        return (p or {}).get(key)
    return f


def m_weight_lb(ctx, as_of, w=None):
    """7-day average of weigh-ins; falls back to the latest one within 3 weeks."""
    ws = ctx.fit.get("weight", {})
    lo = (as_of - timedelta(days=6)).isoformat()
    week = [v["kg"] for k, v in ws.items() if lo <= k <= as_of.isoformat()]
    if week:
        return mean(week) * KG_TO_LB
    v = _latest_on_or_before(ws, as_of, 21)
    return v["kg"] * KG_TO_LB if v else None


def m_long_run_min(ctx, as_of, w=21):
    runs = [a for a in ctx.acts_in(*_win(as_of, w or 21), "run") if not a.get("isRace")]
    return max(((a.get("durationSec") or 0) / 60 for a in runs), default=None) if runs else None


PROTEIN_HIT = 0.93  # "about 150 g": 140 g counts


def complete_kcal(ctx):
    """A logged day under this many kcal is treated as partly logged (plan.json nutrition.completeDayKcal)."""
    return (ctx.plan.get("nutrition") or {}).get("completeDayKcal") or 1200


def is_complete(ctx, r):
    return bool(r) and (r.get("kcal") or 0) >= complete_kcal(ctx)


def nut_days(ctx, start, end, complete=False):
    """Logged Cronometer days. complete=True keeps only fully logged days, so a half-logged
    day doesn't drag averages down or trigger a red check-in."""
    days = (ctx.nut or {}).get("days") or {}
    return [(d.isoformat(), days[d.isoformat()]) for d in daterange(start, end)
            if d.isoformat() in days and (not complete or is_complete(ctx, days[d.isoformat()]))]


def protein_target(ctx):
    return ((ctx.plan.get("nutrition") or {}).get("proteinG")) or 150


def m_protein_avg(ctx, as_of, w=7):
    """Average protein over the days that were logged (unlogged days are left out, not zero)."""
    return mean([r.get("protein") for _, r in nut_days(ctx, *_win(as_of, w or 7), complete=True)])


def m_protein_days(ctx, as_of, w=7):
    rows = nut_days(ctx, *_win(as_of, w or 7), complete=True)
    return sum(1 for _, r in rows if (r.get("protein") or 0) >= protein_target(ctx) * PROTEIN_HIT) if rows else None


def m_lift(exercise):
    def f(ctx, as_of, w=42):
        s, e = (d.isoformat() for d in _win(as_of, w or 42))
        best = None
        for x in strength_sessions(ctx):
            if not (s <= x["date"] <= e):
                continue
            for name, st in x["byExercise"].items():
                if exercise.lower() in name.lower() and st["bestE1rm"]:
                    best = max(best or 0, st["bestE1rm"] * KG_TO_LB)
        return best
    return f


METRICS = {
    # key: (fn, label, unit, better, format, group)
    "race_5k": (_pred("5K"), "5K race prediction", "time", "lower", "time", "speed"),
    "race_10k": (_pred("10K"), "10K race prediction", "time", "lower", "time", "speed"),
    "race_half": (_pred("Half"), "Half marathon prediction", "time", "lower", "time", "speed"),
    "run_pace": (m_run_pace, "Avg run pace (runs ≥2 mi, 28 d)", "/mi", "lower", "pace", "speed"),
    "efficiency": (m_efficiency, "Aerobic efficiency", "m/beat", "higher", "2", "speed"),
    "cadence": (m_cadence, "Run cadence", "spm", "higher", "0", "speed"),
    "vo2max": (m_vo2, "VO2 max", "", "higher", "1", "endurance"),
    "runs_week": (m_runs_week, "Runs per week", "/wk", "higher", "1", "endurance"),
    "run_mi_week": (m_run_mi_week, "Running distance", "mi/wk", "higher", "1", "endurance"),
    "intensity_week": (m_intensity_week, "Intensity minutes", "min/wk", "higher", "0", "endurance"),
    "strength_week": (m_strength_week, "Strength sessions", "/wk", "higher", "1", "strength"),
    "strength_volume": (m_strength_volume_week, "Lifting volume", "lb/wk", "higher", "0", "strength"),
    "long_run_mi": (m_long_run, "Longest run (3 wk)", "mi", "higher", "1", "endurance"),
    "hr_drift": (m_hr_drift, "Long-run HR drift", "%", "lower", "1", "endurance"),
    "late_cadence": (m_late_cadence, "Cadence, last 2 mi of long run", "spm", "higher", "0", "speed"),
    "pace_hr150": (m_pace_hr150, "Pace at HR 150", "/mi", "lower", "pace", "speed"),
    "z2_share": (m_z2_share, "Easy (Zone 2) share of miles", "", "higher", "pct", "endurance"),
    "rhr": (m_rhr, "Resting heart rate", "bpm", "lower", "0", "health"),
    "hrv": (m_hrv, "Overnight HRV", "ms", "higher", "0", "health"),
    "sleep_h": (m_sleep_h, "Sleep", "h", "higher", "1", "health"),
    "sleep_score": (m_sleep_score, "Sleep score", "", "higher", "0", "health"),
    "steps": (m_steps, "Daily steps", "", "higher", "0", "health"),
    "stress": (m_stress, "Avg stress", "", "lower", "0", "health"),
    "weight": (m_weight_lb, "Weight (7-day avg)", "lb", "lower", "1", "health"),
    "long_run_min": (m_long_run_min, "Longest run (3 wk)", "min", "higher", "0", "endurance"),
    "protein_avg": (m_protein_avg, "Protein, logged days (7 d)", "g", "higher", "0", "health"),
    "protein_days": (m_protein_days, "Days at about 150 g protein (7 d)", "days", "higher", "0", "health"),
}


def metric_def(key):
    if key.startswith("lift:"):
        name = key.split(":", 1)[1]
        return (m_lift(name), f"{name.title()} est. 1-rep max", "lb", "higher", "0", "strength")
    return METRICS.get(key)


def eval_metric(ctx, key, as_of, window=None):
    md = metric_def(key)
    if not md:
        return None
    fn = md[0]
    try:
        v = fn(ctx, as_of, window) if window else fn(ctx, as_of)
    except Exception as e:
        print(f"  ! metric {key} failed: {e}")
        return None
    return v if num(v) is not None else None


def weekly_spark(ctx, key, weeks=12, window=None):
    ends = [ctx.today - timedelta(days=7 * i) for i in range(weeks - 1, -1, -1)]
    return [{"date": d.isoformat(), "v": rnd(eval_metric(ctx, key, d, window), 3)} for d in ends]


LOOSE = {"z2_share", "long_run_mi", "long_run_min", "protein_avg", "protein_days", "steps", "sleep_h", "sleep_score", "stress", "strength_volume", "run_mi_week", "intensity_week", "runs_week", "strength_week"}


def trend_read(cur, prev, better, rel_threshold=0.01):
    if cur is None or prev is None:
        return None
    delta = cur - prev
    base = abs(prev) or 1
    if abs(delta) / base < rel_threshold:
        return "flat"
    improving = (delta > 0) == (better == "higher")
    return "improving" if improving else "declining"

# ------------------------------------------------------------------ goals


def eval_goals(ctx, goals_cfg):
    out = []
    for g in goals_cfg.get("goals", []):
        md = metric_def(g.get("metric", ""))
        if not md:
            continue
        _, label, unit, better, fmt, group = md
        better = g.get("better", better)
        start = parse_date(g.get("start")) or ctx.today - timedelta(days=28)
        by = parse_date(g.get("by"))
        current = eval_metric(ctx, g["metric"], ctx.today)
        baseline = g.get("baseline")
        if baseline is None:
            # value as of the start date, or the earliest value available after it
            for i in range(0, max(1, (ctx.today - start).days + 1), 3):
                baseline = eval_metric(ctx, g["metric"], start + timedelta(days=i))
                if baseline is not None:
                    break
        target, note, comparing = g.get("target"), g.get("note"), False
        if ctx.dev.active and g["metric"] in SCALED:
            off, pairs = ctx.dev.offset.get(g["metric"]), ctx.dev.pairs[g["metric"]]
            if off is not None:  # goals.json stays in watch terms; the ring's usual difference moves the target with it
                watch_target = target
                target = round(target + off) if target is not None else None
                baseline = round(baseline + off) if g.get("baseline") is not None else baseline
                if target is not None and target != watch_target:
                    g = {**g, "name": str(g.get("name") or label).replace(f"{watch_target:g}", f"{target:g}")}
                    note = (f"7-day average from Oura. Your goal of {watch_target:g} {unit} on the watch is {target:g} on the ring, "
                            f"from {pairs} nights wearing both.")
            elif current is None or ctx.dev.scale[g["metric"]] == "oura":
                comparing = True
                note = (f"Oura and your watch read this differently, so this goal waits until there are {PAIRS_NEEDED} nights "
                        f"with both ({pairs} so far). Your goal hasn't changed.")
            else:
                note = f"Still graded on your watch's nights while the two devices are compared ({pairs} of {PAIRS_NEEDED} nights with both)."
        prev = eval_metric(ctx, g["metric"], ctx.today - timedelta(days=28))
        trend = trend_read(current, prev, better, 0.03 if g["metric"] in LOOSE else 0.01)
        pct, status = None, "no-data"
        just_started = baseline is None and current is not None
        if just_started:
            baseline = current  # first value we have: progress is measured from here
        if current is not None and target is None:
            status = "no-target"
        if current is not None and target is not None:
            met = current <= target if better == "lower" else current >= target
            base_met = baseline is not None and (baseline <= target if better == "lower" else baseline >= target)
            if baseline is not None and baseline != target and not base_met:
                pct = max(0.0, min(1.0, (current - baseline) / (target - baseline)))
            else:
                pct = 1.0 if met else 0.0
            if not met:
                pct = min(pct, 0.99)
            if met:
                status, pct = "achieved", 1.0
            elif by and start and by > start:
                expected = max(0.0, min(1.0, (ctx.today - start).days / (by - start).days))
                if pct >= expected + 0.1:
                    status = "ahead"
                elif pct < expected - 0.1 or (trend == "declining" and pct < expected):
                    status = "behind"
                else:
                    status = "on-track"
            else:
                # no deadline: "on track" has to mean close to the target, not just moving toward it
                near = (current / target if better == "higher" else target / current) if target and current else 0
                status = "behind" if trend != "improving" else "on-track" if near >= 0.8 else "building"
            if just_started and status not in ("achieved",):
                status = "started"
        if comparing:
            status, pct, trend = "comparing", None, None
        if start > ctx.today:
            status, pct = "not-started", None  # don't grade a plan that hasn't begun
        out.append({
            "id": g.get("id") or g["metric"], "name": g.get("name") or label, "metric": g["metric"], "group": g.get("group") or group,
            "unit": unit, "fmt": fmt, "better": better, "suggested": bool(g.get("suggested")), "note": note,
            "baseline": rnd(baseline, 3), "current": rnd(current, 3), "target": target, "pct": rnd(pct, 3),
            "status": status, "trend": trend, "start": start.isoformat(), "by": by.isoformat() if by else None,
            "spark": weekly_spark(ctx, g["metric"]), "scoreboard": bool(g.get("scoreboard")),
        })
    return out


DEFAULT_GROUPS = [{"id": "speed", "label": "Speed"}, {"id": "endurance", "label": "Endurance"}, {"id": "strength", "label": "Strength"}]


def scoreboard(ctx, goals_cfg, goals):
    cps = [parse_date(c) for c in goals_cfg.get("checkpoints", []) if parse_date(c)]
    rows = []
    for g in goals:
        if not g["scoreboard"]:
            continue
        rows.append({"id": g["id"], "name": g["name"], "metric": g["metric"], "fmt": g["fmt"], "unit": g["unit"], "better": g["better"],
                     "baseline": g["baseline"], "current": g["current"], "target": g["target"], "status": g["status"],
                     "checkpoints": [{"date": c.isoformat(), "reached": c <= ctx.today,
                                      "v": rnd(eval_metric(ctx, g["metric"], c), 3) if c <= ctx.today else None} for c in cps]})
    nxt = next((c for c in cps if c >= ctx.today), None)
    return {"rows": rows, "dates": [c.isoformat() for c in cps], "next": nxt.isoformat() if nxt else None,
            "daysToNext": (nxt - ctx.today).days if nxt else None}


def rings(goals, groups):
    out = {}
    for grp in [g["id"] for g in groups]:
        ps = [g["pct"] for g in goals if g["group"] == grp and g["pct"] is not None]
        out[grp] = rnd(mean(ps), 3) if ps else None
    return out


def _next_planned(ctx, cat, easy=False):
    for i in range(0, 8):
        d = ctx.today + timedelta(days=i)
        for p in plan_for(ctx, d):
            if p.get("cat") == cat and (not easy or easy_cap(p)) and not (i == 0 and ctx.acts_in(d, d, cat)):
                return ("today" if i == 0 else "tomorrow" if i == 1 else d.strftime("%A")), (p.get("title") or "").split(":")[0].split(" · ")[0]
    return None


def group_reads(ctx, goals, groups):
    """One plain sentence per goal group for the top of Progress: what is going well, what is not, and the
    next step. Only words around numbers eval_goals already worked out; a group with no data says so."""
    def t(v):
        v = int(round(v)); return f"{v // 3600}:{v % 3600 // 60:02d}:{v % 60:02d}" if v >= 3600 else f"{v // 60}:{v % 60:02d}"

    def pace(v): return t(v * 60)
    def num1(v): return f"{v:.1f}".rstrip("0").rstrip(".")
    moved = lambda g, f: f", down from {f(g['baseline'])}" if g["baseline"] and g["current"] < g["baseline"] and f(g["current"]) != f(g["baseline"]) else ""
    good = {
        "race_5k": lambda g: f"your 5K prediction is {t(g['current'])}{moved(g, t)}",
        "long_run_min": lambda g: f"your longest recent run is {g['current']:.0f} min, building to {g['target']}",
        "strength_week": lambda g: f"you're lifting {num1(g['current'])} times a week",
        "weight": lambda g: f"your weight averages {g['current']:.1f} lb, heading for {g['target']}",
        "protein_avg": lambda g: f"protein averages {g['current']:.0f} g on logged days",
        "pace_hr150": lambda g: f"you run {pace(g['current'])}/mi at HR 150{moved(g, pace)}",
        "rhr": lambda g: f"your resting HR is {g['current']:.0f}",
        "z2_share": lambda g: f"{g['current'] * 100:.0f}% of your recent miles were easy",
    }
    bad = {
        "strength_week": lambda g: f"you're lifting {num1(g['current'])} times a week, not {num1(g['target'])}",
        "z2_share": lambda g: ("none" if g["current"] < 0.005 else f"only {g['current'] * 100:.0f}%") + " of your miles in the last 2 weeks were easy",
        "weight": lambda g: f"your weight averages {g['current']:.1f} lb, behind the plan for {g['target']}",
        "protein_avg": lambda g: f"protein averages {g['current']:.0f} g on logged days, under {g['target']}",
        "long_run_min": lambda g: f"your longest recent run is {g['current']:.0f} min, behind the build to {g['target']}",
        "race_5k": lambda g: f"your 5K prediction is {t(g['current'])}, behind the pace for {t(g['target'])}",
        "hr_drift": lambda g: f"your heart rate drifted {g['current']:.0f}% on the last long run",
        "vo2max": lambda g: f"VO2 max is {g['current']:.1f}, short of {num1(g['target'])}",
    }
    out = {}
    for grp in [g["id"] for g in groups]:
        gs = [g for g in goals if g["group"] == grp]
        ups = [g for g in gs if g["status"] in ("achieved", "ahead", "on-track")]
        downs = [g for g in gs if g["status"] in ("behind", "building")]
        pick = lambda xs, words: next((g for k in words for g in xs if g["metric"] == k), xs[0] if xs else None)
        up, down = pick(ups, good), pick(downs, bad)
        say = lambda g, words, end: words[g["metric"]](g) if g["metric"] in words else f"{g['name']} is {end}"
        parts = ([say(up, good, "on track")] if up else []) + ([say(down, bad, "behind")] if down else [])
        text = ", but ".join(parts)
        step = None
        waiting = {g["metric"] for g in gs if g["status"] == "no-data"}
        if down and down["metric"] == "strength_week":
            n = _next_planned(ctx, "strength")
            step = f"{n[1]} is {n[0] if n[0] in ('today', 'tomorrow') else 'on ' + n[0]}." if n else None
        elif down and down["metric"] in ("z2_share", "hr_drift"):
            n = _next_planned(ctx, "run", easy=True)
            step = f"Keep {n[0]}’s run at HR {Z2_MAX_HR} or lower." if n else None
        elif waiting & {"weight", "protein_avg"}:
            step = " and ".join(x for x in ("weigh in" if "weight" in waiting else "", "log one full day of food" if "protein_avg" in waiting else "") if x) + "."
            step = step[0].upper() + step[1:]
        out[grp] = {"text": (text[0].upper() + text[1:] + ".") if text else None, "next": step}
    return out


# ------------------------------------------------------------------ plan


def plan_week(ctx, d):
    start = parse_date(ctx.plan.get("start"))
    return (d - start).days // 7 + 1 if start and d >= start else None


def plan_for(ctx, d):
    """The day's sessions after drag-and-drop moves saved in manual_data.json.
    moves = {"<original date>|<cat>": "<new date>"}; each item carries "orig" so it can be moved again."""
    moves = (ctx.manual.get("moves") or {})
    ds = d.isoformat()
    out = [{**p, "orig": ds} for p in _plan_base(ctx, d) if f"{ds}|{p.get('cat')}" not in moves]
    for key, to in sorted(moves.items()):
        od, _, cat = key.partition("|")
        if to != ds or od == ds:
            continue
        try:
            src = date.fromisoformat(od)
        except ValueError:
            continue
        out += [{**p, "orig": od, "movedFrom": od} for p in _plan_base(ctx, src) if p.get("cat") == cat]
    return out


def _plan_base(ctx, d):
    start, end = parse_date(ctx.plan.get("start")), parse_date(ctx.plan.get("end"))
    if (start and d < start) or (end and d > end):
        return []  # don't grade weeks outside the plan
    dow = DOW[d.weekday()]
    wk = plan_week(ctx, d)
    over = ((ctx.plan.get("weeks") or {}).get(str(wk)) or {}).get(dow) if wk else None
    base = (ctx.plan.get("days") or {}).get(dow, []) or []
    if over is None:
        return base
    # an override replaces the base session of the same category, keeping its fields as defaults
    out = []
    for o in over:
        b = next((x for x in base if x.get("cat") == o.get("cat")), {})
        out.append({**b, **o})
    return out + [x for x in base if x.get("cat") not in {o.get("cat") for o in over}]


def current_block(ctx, d):
    for b in ctx.plan.get("blocks") or []:
        if parse_date(b["start"]) <= d <= parse_date(b["end"]):
            return b
    return None


def plan_status(ctx):
    t = ctx.today
    start, end = parse_date(ctx.plan.get("start")), parse_date(ctx.plan.get("end"))
    if not start:
        return None
    wk = plan_week(ctx, t)
    ws = week_start(t)
    over = (ctx.plan.get("weeks") or {}).get(str(wk)) or {} if wk else {}
    run_mi = sum((a.get("distanceM") or 0) for a in ctx.acts_in(ws, ws + timedelta(days=6), "run")) / M_PER_MI
    return {"name": ctx.plan.get("name"), "start": start.isoformat(), "end": end.isoformat() if end else None,
            "week": wk, "weeks": ((end - start).days + 1) // 7 if end else None,
            "startsInDays": (start - t).days if t < start else 0, "finished": bool(end and t > end),
            "block": current_block(ctx, t) or (current_block(ctx, start) if t < start else None),
            "targetMi": over.get("targetMi"), "weekNote": over.get("note"), "runMiThisWeek": rnd(run_mi, 1),
            "targetRunMin": over.get("targetRunMin"), "liftSets": over.get("liftSets"), "weightTarget": over.get("weightLb"),
            "runMinThisWeek": round(sum((a.get("durationSec") or 0) for a in ctx.acts_in(ws, ws + timedelta(days=6), "run")) / 60),
            "rules": ctx.plan.get("rules") or [], "source": ctx.plan.get("source"),
            "missedRule": ctx.plan.get("missedRule"), "flags": ctx.plan.get("flags") or [], "zones": ctx.plan.get("zones") or []}


NOT_EASY = re.compile(r"tempo|threshold|interval|time trial|race|hill", re.I)


def easy_cap(p):
    """Heart-rate cap for a planned run, or None when the plan asks for harder running that day."""
    if p.get("cat") != "run" or NOT_EASY.search(f"{p.get('title') or ''} {p.get('detail') or ''}"):
        return None
    return Z2_MAX_HR


def with_easy_cap(ctx, b):
    """Tag a finished run with the plan's easy cap, so the page can show whether it stayed easy."""
    if b["cat"] == "run":
        caps = [easy_cap(p) for p in plan_for(ctx, parse_date(b["date"])) if p.get("cat") == "run"]
        if caps and all(caps):
            b["easyCap"] = caps[0]
    return b


def day_card(ctx, d):
    ds = d.isoformat()
    planned = plan_for(ctx, d)
    done = [a for a in ctx.acts if a["date"] == ds]
    manual = [m for m in ctx.manual_sessions if m["date"] == ds]
    done_cats = {a["cat"] for a in done} | {m["cat"] for m in manual}
    items = []
    for p in planned:
        hit = p.get("cat") in done_cats
        st = "done" if hit else ("today" if d == ctx.today else ("skipped" if p.get("optional") and d < ctx.today else ("missed" if d < ctx.today else "upcoming")))
        items.append({**p, "status": st, "easyCap": easy_cap(p)})
    extra = [a for a in done if a["cat"] not in {p.get("cat") for p in planned}]
    return {"date": ds, "dow": DOW[d.weekday()], "planned": items, "activities": [with_easy_cap(ctx, act_brief(a)) for a in done],
            "manual": manual, "extra": [act_brief(a) for a in extra],
            "note": (ctx.manual.get("notes") or {}).get(ds), "isToday": d == ctx.today, "isPast": d < ctx.today}


def week_adherence(ctx, ws):
    planned, done = {}, {}
    upcoming = 0
    for i in range(7):
        d = ws + timedelta(days=i)
        today_done = {a["cat"] for a in ctx.acts if a["date"] == d.isoformat()} | {m["cat"] for m in ctx.manual_sessions if m["date"] == d.isoformat()}
        for p in plan_for(ctx, d):
            if p.get("optional"):
                continue  # optional sessions (bike or rest) never count against adherence
            if d > ctx.today or (d == ctx.today and p.get("cat") not in today_done):
                upcoming += 1
                continue
            planned[p["cat"]] = planned.get(p["cat"], 0) + 1
    we = min(ws + timedelta(days=6), ctx.today)
    for c in planned:
        done[c] = ctx.sessions_in(ws, we, c)
    tot = sum(planned.values())
    hit = sum(min(done[c], planned[c]) for c in planned)
    return {"weekStart": ws.isoformat(), "planned": tot, "hit": hit, "upcoming": upcoming, "total": tot + upcoming,
            "pct": rnd(hit / tot, 3) if tot else None, "byCat": {c: [min(done[c], planned[c]), planned[c]] for c in planned}}

# ------------------------------------------------------------------ builders


def act_brief(a):
    p = run_pace(a) if a["cat"] == "run" else None
    return {k: a.get(k) for k in ("id", "date", "start", "name", "cat", "typeKey", "durationSec", "distanceM", "kcal",
                                  "avgHr", "maxHr", "aerobicTE", "anaerobicTE", "load", "cadence", "elevGainM", "sets", "reps", "isRace", "pr")} | {"pace": rnd(p, 3)}


def act_full(ctx, a):
    b = with_easy_cap(ctx, act_brief(a))
    det = ctx.details.get(str(a["id"])) or {}
    if det.get("splits"):
        b["splits"] = [{"mi": rnd((s.get("distM") or 0) / M_PER_MI, 2),
                        "pace": rnd((s["durSec"] / 60) / (s["distM"] / M_PER_MI), 3) if s.get("distM") and s.get("durSec") and s["distM"] > 50 else None,
                        "avgHr": s.get("avgHr"), "cadence": rnd(s.get("cadence"), 0)} for s in det["splits"]]
    tr = det.get("track") or {}
    if tr.get("route"):
        b["route"] = tr["route"]
    if tr.get("stream"):
        b["stream"] = tr["stream"]
    if det.get("zones"):
        b["zones"] = det["zones"]
    if det.get("splits"):
        b["splits"] = [dict(x, elevGainFt=rnd((s.get("elevGainM") or 0) * 3.28084, 0)) for x, s in zip(b["splits"], det["splits"])]
    if det.get("sets"):
        grouped = {}
        for i, s in enumerate(det["sets"]):
            grouped.setdefault(s["exercise"], []).append({"reps": s.get("reps"), "lb": rnd((s.get("weightKg") or 0) * KG_TO_LB, 0) or None,
                                                          "i": i, "guessed": bool(s.get("guessed")), "named": bool(s.get("named"))})
        b["exercises"] = [{"name": k, "sets": v} for k, v in grouped.items()]
    return b


def build_today(ctx):
    t = ctx.today
    rec = ctx.day(t) or {}
    yday = ctx.day(t - timedelta(days=1)) or {}
    last7 = [ctx.day(t - timedelta(days=i)) or {"date": (t - timedelta(days=i)).isoformat()} for i in range(6, -1, -1)]

    def tile(key, label, unit, goal_key=None, transform=lambda v: v):
        if key != "steps":  # calories and distance are worked out differently by each device: compare like with like
            ring = lambda r: ctx.dev.src(r, key) != "garmin"  # "both" is the ring plus a workout it missed
            same = lambda r: ring(r) == ring(rec)
            week, yest = [r if same(r) else {"date": r["date"]} for r in last7], yday if same(yday) else {}
        else:
            week, yest = last7, yday
        v = transform(rec.get(key)) if rec.get(key) is not None else None
        prior = [transform(r.get(key)) for r in week[:-1] if r.get(key) is not None]
        avg = mean(prior)
        goal = rec.get(goal_key) if goal_key else None
        return {"key": key, "label": label, "unit": unit, "value": v, "goal": goal,
                "pct": rnd(v / goal, 3) if (v is not None and goal) else None,
                "avg7": rnd(avg, 1), "yesterday": transform(yest.get(key)) if yest.get(key) is not None else None,
                "spark": [{"date": r["date"], "v": transform(r.get(key)) if r.get(key) is not None else None,
                           "goal": r.get(goal_key) if goal_key else None} for r in week]}

    # intensity minutes: Garmin's goal is weekly (vigorous counts double), so show week-to-date
    ws = week_start(t)
    wk = [ctx.day(d) or {} for d in daterange(ws, t)]
    im_week = sum((r.get("modMin") or 0) + 2 * (r.get("vigMin") or 0) for r in wk) if any(wk) else None
    im_goal = rec.get("intensityGoalWeekly") or 150
    im_tile = {"key": "intensity", "label": "Intensity minutes", "unit": "min this week", "value": im_week, "goal": im_goal,
               "pct": rnd(im_week / im_goal, 3) if im_week is not None else None, "avg7": None,
               "today": (rec.get("modMin") or 0) + 2 * (rec.get("vigMin") or 0) if rec else None,
               "spark": [{"date": r["date"], "v": ((r.get("modMin") or 0) + 2 * (r.get("vigMin") or 0)) if r.get("modMin") is not None else None} for r in last7]}
    # Mon..Sun of this week, split moderate / vigorous (vigorous counts double toward the goal)
    im_tile["week"] = [{"date": d.isoformat(), "future": d > t,
                        "mod": (ctx.day(d) or {}).get("modMin"), "vig": (ctx.day(d) or {}).get("vigMin")}
                       for d in daterange(ws, ws + timedelta(days=6))]

    tiles = [tile("steps", "Steps", "steps", "stepGoal"), im_tile,
             tile("activeKcal", "Active calories", "kcal"), tile("floors", "Floors climbed", "floors", "floorsGoal"),
             tile("distanceM", "Distance", "mi", transform=lambda v: round(v / 1609.344, 2))]
    if ctx.dev.active:
        tiles[0].update({"added": rec.get("stepsAdded") or 0, "partial": bool(rec.get("stepsPartial"))})
        im_tile["workoutsOnly"] = True
        tiles = [x for x in tiles if x["key"] != "floors" or x["value"] is not None]  # the ring doesn't count floors
        for x in tiles:
            if x["key"] == "distanceM" and ctx.dev.src(rec, "distanceM") != "garmin":
                x["label"] = "Movement, as walking distance"
            x["device"] = "garmin" if x["key"] in ("intensity", "floors") else ctx.dev.src(rec, x["key"])
            if x["key"] == "steps":
                for p in x["spark"]:
                    p["device"] = ctx.dev.src(ctx.day(p["date"]), "steps")

    # recovery: today's sleep may be missing (watch off / not synced) -> fall back with a flag
    sleep = rec.get("sleep")
    sleep_note = None
    if not sleep and (yday.get("sleep")):
        sleep, sleep_note = yday["sleep"], "Last night's sleep isn't synced yet; showing the night before."
    hrv = dict(rec.get("hrv") or {})
    night_dev = ctx.dev.src(rec, "night")  # today's readings are only ever compared with the same device's
    scale = night_dev if ctx.dev.active else None
    if night_dev == "oura" and hrv:
        lo, hi, n = ctx.dev.hrv_range(t)
        hrv.update({"low": lo, "high": hi, "rangeNights": n, "rangeNeeds": RANGE_NIGHTS})
    hrv_series = [{"date": d.isoformat(), "v": next(iter(ctx.readings("hrv", d, d, scale)), None)} for d in daterange(t - timedelta(days=13), t)]
    rhr28 = ctx.readings("rhr", t - timedelta(days=28), t - timedelta(days=1), scale)
    hrv28 = ctx.readings("hrv", t - timedelta(days=28), t - timedelta(days=1), scale)
    if night_dev == "oura":  # a couple of nights is not an average yet
        rhr28, hrv28 = (x if len(x) >= 5 else [] for x in (rhr28, hrv28))
    readiness = (rec.get("readiness") or {})
    recovery = {
        "sleep": sleep, "sleepNote": sleep_note, "sleepAvg7": rnd(m_sleep_h(ctx, t - timedelta(days=1), 7), 2),
        "sleepScoreAvg7": rnd(mean(ctx.like_today("sleep", "night", t - timedelta(days=7), t - timedelta(days=1), sub="score")), 0),
        "rhr": rec.get("rhr"), "rhrAvg28": rnd(mean(rhr28), 1),
        "hrv": hrv or None, "hrvSeries": hrv_series, "hrvAvg28": rnd(mean(hrv28), 0),
        "bb": {k: rec.get(k) for k in ("bbWake", "bbNow", "bbHigh", "bbLow", "bbCharged", "bbDrained")} if rec else None,
        "stress": {"avg": rec.get("stressAvg"), "highMin": round(rec["stressHighSec"] / 60) if rec.get("stressHighSec") else None,
                   "avg7": rnd(m_stress(ctx, t - timedelta(days=1), 7), 0)} if rec else None,
        "device": night_dev, "readinessDevice": ctx.dev.src(rec, "readiness") if readiness else night_dev if ctx.dev.active else "garmin",
        "dayStress": rec.get("ouraStress"),
        "tempF": rnd(rec["tempC"] * 1.8, 1) if num(rec.get("tempC")) is not None else None,
        "spo2": rnd(rec.get("spo2"), 1), "spo2Avg28": rnd(mean(ctx.day_vals("spo2", t - timedelta(days=28), t - timedelta(days=1))), 1),
        "dayStressAvg7": rnd(mean(ctx.day_vals("ouraStress", t - timedelta(days=7), t - timedelta(days=1), sub="highSec")), 0),
        "readiness": readiness.get("morning"), "readinessLatest": readiness.get("latest"),
        "trainingStatus": ctx.fit.get("trainingStatus"),
    }
    card = day_card(ctx, t)
    verdict = recovery_verdict(ctx, recovery)
    return {"date": t.isoformat(), "tiles": tiles, "recovery": recovery, "workout": card,
            "verdict": verdict, "call": todays_call(ctx, recovery, card, verdict),
            "last7": [{"date": r["date"], "steps": r.get("steps"), "stepGoal": r.get("stepGoal"),
                       "sleepH": rnd((r.get("sleep") or {}).get("totalSec", 0) / 3600, 2) if r.get("sleep") else None,
                       "sleepScore": (r.get("sleep") or {}).get("score")} for r in last7]}


SLEEP_TARGET_H = 7      # the check-in's green line
TEMP_HIGH_F = 0.9        # 0.5°C above your own normal
SLEEP_WEEK_RED_H = 6.5  # the check-in's red line


def recovery_verdict(ctx, rec):
    """The one recovery answer for the whole page: Today's headline, the readiness card and the
    next-workout cue all read this. A big signal weighs 2 and a small one 1.
    level: ready (0) | mostly (1) | ease (2-3) | rest (4+) | unknown (nothing synced)."""
    big, small = [], []
    rd, hrv, sl = rec.get("readiness") or {}, rec.get("hrv") or {}, rec.get("sleep")
    score = rd.get("score")
    if str(rd.get("level") or "").upper() in ("LOW", "POOR", "VERY_LOW") or (score is not None and score < 50):
        big.append(f"{'Oura' if rec.get('readinessDevice') == 'oura' else 'Garmin'} readiness is low{f' ({score})' if score is not None else ''}")
    if hrv.get("lastNight") and hrv.get("low") and hrv["lastNight"] < hrv["low"]:
        big.append(f"HRV is {hrv['lastNight']} ms, below your normal {hrv['low']}–{hrv['high']}")
    if rec.get("rhr") and rec.get("rhrAvg28") and rec["rhr"] - rec["rhrAvg28"] >= 5:
        big.append(f"resting HR is {rec['rhr'] - rec['rhrAvg28']:.0f} bpm above your 4-week average")
    if (rec.get("tempF") or 0) >= TEMP_HIGH_F:  # often an early sign of illness, so it counts double when it is large
        (big if rec["tempF"] >= 2 * TEMP_HIGH_F else small).append(f"your temperature is {rec['tempF']:.1f}°F above your normal")
    acwr = (rec.get("trainingStatus") or {}).get("acwr")
    if acwr and acwr > 1.5:
        big.append(f"training load is climbing fast (this past week is {acwr:.1f}x your 4-week average)")
    known = bool(sl and sl.get("totalSec") and not rec.get("sleepNote"))
    if known:
        m = round(sl["totalSec"] / 60)
        if m < SLEEP_TARGET_H * 60:
            (big if m < 360 else small).append(f"you slept {m // 60}h {m % 60:02d}m (target {SLEEP_TARGET_H} h)")
    if ctx.plan.get("checkin"):
        # knee, energy and this week's sleep come from the check-in, so the two can't disagree
        for it in checkin_week(ctx, week_start(ctx.today))["items"]:
            if it["score"] != "red":
                continue
            if it["id"] == "sleep" and it["value"] is not None:
                small.append(f"sleep averages {it['value']:.1f} h this week")
            elif it["id"] == "knee":
                big.append("knee or tendon pain is flagged this week")
            elif it["id"] == "energy":
                small.append("energy is flagged this week")
    weight = 2 * len(big) + len(small)
    why = big + small
    if not why and not (known or hrv.get("lastNight") or score is not None):
        return {"level": "unknown", "word": "No reading yet", "why": [], "text": "Not enough recovery data today. Go by feel."}
    level = "ready" if weight == 0 else "mostly" if weight == 1 else "ease" if weight <= 3 else "rest"
    word = {"ready": "Ready", "mostly": "Mostly ready", "ease": "Keep it easy", "rest": "Recover today"}[level]
    if why:
        text = why[0] + (", and " + why[1] if len(why) == 2 else "".join(f", {w}" for w in why[1:-1]) + f", and {why[-1]}" if len(why) > 2 else "")
        text = text[0].upper() + text[1:] + "."
    else:
        text = "Nothing is holding you back."
    return {"level": level, "word": word, "why": why, "text": text}


def todays_call(ctx, rec, card, verdict):
    notes = []
    planned = [p for p in card["planned"] if p["status"] != "done"]
    done = [p for p in card["planned"] if p["status"] == "done"]
    plan_txt = planned[0]["title"] if planned else None
    hard = any(p.get("intensity") == "hard" or p.get("cat") == "strength" for p in planned)
    base = ctx.plan.get("rhrBaseline")
    if base and rec.get("device") == "oura":  # the plan's baseline was measured on the watch
        base = round(base + ctx.dev.offset["rhr"]) if "rhr" in ctx.dev.offset else None
    if base and rec.get("rhr") and rec["rhr"] >= base + 5 and any(p.get("intensity") == "hard" for p in planned):
        notes.append(f"Resting HR {rec['rhr']} is 5+ above your {base} baseline: your plan says to go easy instead of doing the hard workout.")
    level = verdict["level"]
    if done and not planned:
        headline, tone = "Today's workout is done. Recover well.", "good"
    elif not plan_txt or all(p["cat"] == "other" and p["title"].startswith("Rest") for p in planned):
        headline, tone = "Rest day on the plan. A walk counts.", "neutral"
    elif level == "rest":
        headline, tone = (f"Swap “{plan_txt}” for something easy, or rest" if hard else f"“{plan_txt}” only if it feels good, or rest"), "caution"
    elif level == "ease":
        headline, tone = (f"Go ahead with “{plan_txt}”, but hold back on effort" if hard else f"“{plan_txt}” is right for today. Keep it easy."), "caution" if hard else "neutral"
    elif level == "unknown":
        headline, tone = f"“{plan_txt}” as planned", "neutral"
    else:
        headline, tone = f"Green light for “{plan_txt}”", "good"
    return {"headline": headline, "tone": tone, "notes": notes}


def build_training(ctx):
    t = ctx.today
    ws = week_start(t)
    window_start = t - timedelta(days=180)
    acts = [act_full(ctx, a) for a in ctx.acts]  # full history: the log has search and period filters
    weeks = []
    for i in range(15, -1, -1):
        w = ws - timedelta(days=7 * i)
        we = w + timedelta(days=6)
        a = ctx.acts_in(w, we)
        mins = {c: round(sum((x.get("durationSec") or 0) for x in a if x["cat"] == c) / 60) for c in CATS}
        runs = [x for x in a if x["cat"] == "run"]
        weeks.append({"weekStart": w.isoformat(), "runMi": rnd(sum((x.get("distanceM") or 0) for x in runs) / M_PER_MI, 1),
                      "runs": len(runs), "strength": ctx.sessions_in(w, we, "strength"), "minutes": mins,
                      "load": round(sum((x.get("load") or 0) for x in a)) or None, "upcoming": w > t,
                      "partial": w <= t < we, **{"adherence": week_adherence(ctx, w)}})
    runs = [a for a in ctx.acts if a["cat"] == "run" and a["date"] >= (t - timedelta(days=180)).isoformat()]
    pace_pts = [{"date": a["date"], "pace": rnd(run_pace(a), 3), "mi": rnd((a.get("distanceM") or 0) / M_PER_MI, 2),
                 "hr": a.get("avgHr"), "race": a.get("isRace"), "name": a["name"]} for a in runs if run_pace(a)]
    return {
        "activities": acts,
        "thisWeek": [day_card(ctx, ws + timedelta(days=i)) for i in range(7)],
        "planStatus": plan_status(ctx),
        "z2Weekly": [{"weekStart": w["weekStart"], "share": rnd(m_z2_share(ctx, min(parse_date(w["weekStart"]) + timedelta(days=6), t), 7), 3),
                      "runMi": w["runMi"]} for w in weeks[-10:] if not w["upcoming"]],
        "nextWeek": [day_card(ctx, ws + timedelta(days=7 + i)) for i in range(7)],
        "plan": ctx.plan,
        "weeks": weeks,
        "running": {
            "pace": sorted(pace_pts, key=lambda p: p["date"]),
            "efficiency": weekly_spark(ctx, "efficiency", 16, 28),
            "cadence": weekly_spark(ctx, "cadence", 16, 28),
        },
    }


LIFT_GROUPS = (("legs", ("squat", "deadlift", "lunge", "leg ", "leg press", "calf", "hip", "glute", "rdl", "step", "split")),
               ("push", ("bench", "press", "push", "dip", "fly", "tricep", "chest")),
               ("pull", ("row", "pulldown", "pull", "curl", "chin", "face", "lat ", "bicep")))


def lift_group(name):
    n = name.lower() + " "
    return next((g for g, keys in LIFT_GROUPS if any(k in n for k in keys)), "other")


def working_sets(sets, name):
    """The session's working sets for one exercise: warm-ups (under 80% of the top weight) and guessed sets left out."""
    rows = [x for x in sets if x.get("exercise") == name and not x.get("guessed") and (x.get("reps") or 0) > 0]
    top = max((x.get("weightKg") or 0) for x in rows) if rows else 0
    return [{"lb": rnd((x.get("weightKg") or 0) * KG_TO_LB, 0) or None, "reps": x.get("reps")}
            for x in rows if not top or (x.get("weightKg") or 0) >= top * 0.8]


def target_reps(ctx):
    """Top of this week's rep range from the plan (e.g. "3 x 8–10" -> (8, 10))."""
    import re
    txt = str((plan_status(ctx) or {}).get("liftSets") or "")
    m = re.search(r"(\d+)\s*[–-]\s*(\d+)\s*$", txt) or re.search(r"x\s*(\d+)()", txt)
    if not m:
        return None
    lo = int(m.group(1)); hi = int(m.group(2) or lo)
    return [lo, hi]


def next_target(work, rng):
    """Double progression: once every working set reaches the top of the range, add weight; otherwise add a rep."""
    if not work or not work[0].get("lb"):
        return None
    lb = max(w["lb"] or 0 for w in work)
    top = [w for w in work if (w["lb"] or 0) == lb]
    reps = min(w["reps"] or 0 for w in top)
    if rng and reps >= rng[1]:
        return {"lb": lb + (10 if lb >= 135 else 5), "reps": rng[0], "why": f"Every set hit {rng[1]}, so add weight"}
    goal = min(reps + 1, rng[1]) if rng else reps + 1
    return {"lb": lb, "reps": goal, "why": f"Same weight, {goal} reps in every set" + (f" (range {rng[0]}–{rng[1]})" if rng else "")}


ODD_JUMP = 0.3  # strength doesn't move this much between two sessions; how a weight was entered does


def odd_jump(points):
    """True when a lift's last session is 30%+ away from the one before: worth checking, not a gain or a loss."""
    if len(points) < 2:
        return False
    prev, last = points[-2], points[-1]
    a, b = (prev["e1rm"], last["e1rm"]) if prev["e1rm"] and last["e1rm"] else (prev["topLb"], last["topLb"])
    return bool(a and b and abs(b - a) / a >= ODD_JUMP)


def build_progress(ctx, goals_cfg):
    t = ctx.today
    goals = eval_goals(ctx, goals_cfg)
    groups = goals_cfg.get("groups") or DEFAULT_GROUPS
    improvements = []
    for key in ("pace_hr150", "race_5k", "race_half", "run_pace", "efficiency", "cadence", "vo2max", "runs_week", "run_mi_week",
                "long_run_mi", "z2_share", "strength_week", "strength_volume", "rhr", "hrv", "sleep_h", "steps", "weight"):
        md = metric_def(key)
        win = 28 if key in ("rhr", "hrv", "sleep_h", "steps", "stress") else None
        cur = eval_metric(ctx, key, t, win)
        prev = eval_metric(ctx, key, t - timedelta(days=28), win)
        base = eval_metric(ctx, key, t - timedelta(days=84), win)
        improvements.append({"key": key, "label": md[1], "unit": md[2], "fmt": md[4], "better": md[3], "group": md[5],
                             "current": rnd(cur, 3), "prev": rnd(prev, 3), "baseline": rnd(base, 3),
                             "read": trend_read(cur, prev, md[3], 0.03 if key in LOOSE else 0.01),
                             "readBase": trend_read(cur, base, md[3], 0.03 if key in LOOSE else 0.01)})

    # strength progression per exercise
    sess = strength_sessions(ctx)
    ex = {}
    for s in sorted(sess, key=lambda x: x["date"]):
        for name, st in s["byExercise"].items():
            e = ex.setdefault(name, {"name": name, "sessions": 0, "points": [], "group": lift_group(name)})
            e["sessions"] += 1
            e["points"].append({"date": s["date"], "e1rm": rnd((st["bestE1rm"] or 0) * KG_TO_LB, 0) or None,
                                "topLb": rnd((st["topKg"] or 0) * KG_TO_LB, 0) or None, "reps": st["reps"], "sets": st["sets"],
                                "work": working_sets(s["sets"], name)})
    rep_hi = target_reps(ctx)
    for e in ex.values():
        e["next"] = next_target(e["points"][-1]["work"], rep_hi)
        e["repRange"] = rep_hi
        e["check"] = odd_jump(e["points"])
    exercises = sorted(ex.values(), key=lambda e: -e["sessions"])[:12]
    ws = week_start(t)
    strength_weeks = []
    for i in range(11, -1, -1):
        w = ws - timedelta(days=7 * i)
        we = w + timedelta(days=6)
        vol = sum(s["volumeKg"] for s in sess if w.isoformat() <= s["date"] <= we.isoformat())
        strength_weeks.append({"weekStart": w.isoformat(), "sessions": ctx.sessions_in(w, we, "strength"), "volumeLb": round(vol * KG_TO_LB)})

    # consistency
    start = ws - timedelta(days=7 * 25)
    heat = []
    for d in daterange(start, ws + timedelta(days=6)):
        a = [x for x in ctx.acts if x["date"] == d.isoformat()]
        m = [x for x in ctx.manual_sessions if x["date"] == d.isoformat()]
        heat.append({"date": d.isoformat(), "min": round(sum((x.get("durationSec") or 0) for x in a) / 60), "n": len(a) + len(m),
                     "cats": sorted({x["cat"] for x in a} | {x["cat"] for x in m}), "future": d > t})
        # other daily habits, for the optional layers on the Consistency calendar
        rec = ctx.day(d) or {}
        sl = rec.get("sleep") or {}
        food = ((ctx.nut or {}).get("days") or {}).get(d.isoformat()) or {}
        heat[-1].update({"steps": rec.get("steps"), "stepGoal": rec.get("stepGoal"),
                         **({"stepsFrom": ctx.dev.src(rec, "steps"), "sleepFrom": ctx.dev.src(rec, "night")} if ctx.dev.active else {}),
                         "protein": food.get("protein"), "sleepH": rnd(sl["totalSec"] / 3600, 1) if sl.get("totalSec") else None})
    week_hits = []
    for i in range(1, 27):
        w = ws - timedelta(days=7 * i)
        n = len(ctx.acts_in(w, w + timedelta(days=6))) + len({m["date"] for m in ctx.manual_sessions if w.isoformat() <= m["date"] <= (w + timedelta(days=6)).isoformat()})
        week_hits.append(n >= 3)
    streak = 0
    for h in week_hits:
        if not h:
            break
        streak += 1
    adh = [week_adherence(ctx, ws - timedelta(days=7 * i)) for i in range(1, 13)]
    plan_streak = 0
    for a in adh:  # the plan counts a minimum week as a win, so the streak does too
        if a["pct"] is None or (a["pct"] < 0.8 and minimum_week_hit(ctx, parse_date(a["weekStart"]))["status"] != "hit"):
            break
        plan_streak += 1
    active28 = len({x["date"] for x in ctx.acts_in(t - timedelta(days=27), t)} | {m["date"] for m in ctx.manual_sessions if m["date"] >= (t - timedelta(days=27)).isoformat()})

    # PRs
    prs = []
    for p in ctx.fit.get("prs", []):
        d = parse_date(p.get("date"))
        prs.append({**p, "isNew": bool(d and (t - d).days <= 30)})

    # fitness series
    vo2 = sorted(({"date": k, "v": v} for k, v in ctx.fit.get("vo2", {}).items()), key=lambda x: x["date"])
    preds = sorted(({"date": k, **v} for k, v in ctx.fit.get("racePredictions", {}).items()), key=lambda x: x["date"])
    weight = sorted(({"date": k, "v": rnd(v["kg"] * KG_TO_LB, 1)} for k, v in ctx.fit.get("weight", {}).items()), key=lambda x: x["date"])

    # sleep consistency: spread of bedtimes over last 14 nights
    beds = []
    for d in daterange(t - timedelta(days=13), t):
        s = (ctx.day(d) or {}).get("sleep") or {}
        if s.get("start"):
            dt = datetime.utcfromtimestamp(s["start"] / 1000)
            mins = dt.hour * 60 + dt.minute
            beds.append(mins + 1440 if mins < 12 * 60 else mins)  # after-midnight bedtimes stay continuous
    bed_sd = rnd(statistics.pstdev(beds), 0) if len(beds) >= 5 else None
    bed_avg = mean(beds)
    return {
        "goals": goals, "groups": groups, "rings": rings(goals, groups), "reads": group_reads(ctx, goals, groups), "improvements": improvements,
        "scoreboard": scoreboard(ctx, goals_cfg, goals), "planName": goals_cfg.get("plan"),
        "strength": {"weeks": strength_weeks, "exercises": exercises, "hasData": bool(sess), "hasWeights": any(s["volumeKg"] for s in sess)},
        "consistency": {"heatmap": heat, "weekStreak": streak, "planStreak": plan_streak, "active28": active28, "adherence": list(reversed(adh))},
        "prs": prs,
        "series": {
            "vo2": vo2, "predictions": preds, "weight": weight,
            "rhr": weekly_spark(ctx, "rhr", 16, 7), "hrv": weekly_spark(ctx, "hrv", 16, 7),
            "sleep": weekly_spark(ctx, "sleep_h", 16, 7), "steps": weekly_spark(ctx, "steps", 16, 7),
            "runPace": weekly_spark(ctx, "run_pace", 16, 28),
        },
        "sleepConsistency": {"bedtimeSdMin": bed_sd, "avgBedtimeMin": rnd(bed_avg % 1440, 0) if bed_avg else None, "nights": len(beds)},
        "resilience": ctx.dev.resilience(), "cardioAge": ctx.dev.cardio_age(),
        "loadBalance": (ctx.fit.get("trainingStatus") or {}).get("loadBalance"),
    }


COVERAGE_KEYS = [("steps", None), ("floors", None), ("activeKcal", None), ("modMin", None), ("rhr", None),
                 ("stressAvg", None), ("bbHigh", None), ("sleep", "totalSec"), ("sleep", "score"),
                 ("hrv", "lastNight"), ("readiness", "morning")]


def coverage(ctx, days=28):
    t = ctx.today
    start = t - timedelta(days=days - 1)
    rows = []
    for key, sub in COVERAGE_KEYS:
        if ctx.dev.active and key in ("floors", "stressAvg", "bbHigh"):
            continue  # watch-only all-day numbers, which the ring replaces or doesn't have
        n = 0
        for d in daterange(start, t):
            r = ctx.day(d) or {}
            v = r.get(key)
            if sub:
                v = v.get(sub) if isinstance(v, dict) else None
            if v is not None:
                n += 1
        rows.append({"metric": f"{key}.{sub}" if sub else key, "days": n, "of": days})
    f = ctx.fit
    rows += [
        {"metric": "activities (all types, 28d)", "days": len(ctx.acts_in(start, t)), "of": None},
        {"metric": "strength activities (28d)", "days": len(ctx.acts_in(start, t, "strength")), "of": None},
        {"metric": "vo2max points", "days": len(f.get("vo2", {})), "of": None},
        {"metric": "race prediction snapshots", "days": len(f.get("racePredictions", {})), "of": None},
        {"metric": "personal records", "days": len(f.get("prs", [])), "of": None},
        {"metric": "weigh-ins", "days": len(f.get("weight", {})), "of": None},
        {"metric": "Cronometer days logged (28d)", "days": len(nut_days(ctx, start, t)), "of": None},
        {"metric": "training status", "days": 1 if f.get("trainingStatus") else 0, "of": 1},
    ]
    return rows


# ------------------------------------------------------------------ nutrition + weekly check-in


def weight_target(ctx, d):
    wk = plan_week(ctx, d)
    if not wk:
        return None
    end = parse_date(ctx.plan.get("end"))
    if end and d > end:
        wk = max(int(k) for k in (ctx.plan.get("weeks") or {"0": 0}))
    return ((ctx.plan.get("weeks") or {}).get(str(wk)) or {}).get("weightLb")


def _nut_row(ds, r, full=None):
    return {"date": ds, **{k: r.get(k) for k in ("kcal", "protein", "carbs", "netCarbs", "fat", "fiber")},
            "partial": full is not None and (r.get("kcal") or 0) < full} if r else {"date": ds}


def build_nutrition(ctx):
    t = ctx.today
    N = ctx.plan.get("nutrition") or {}
    nut = ctx.nut or {}
    days = nut.get("days") or {}
    target = protein_target(ctx)
    dow = DOW[t.weekday()]
    carb = (N.get("carbDays") or {}).get(dow)
    full = complete_kcal(ctx)
    last14 = [_nut_row(d.isoformat(), days.get(d.isoformat()), full) for d in daterange(t - timedelta(days=13), t)]
    ws = week_start(t)
    wk_rows = [r for _, r in nut_days(ctx, ws, t, complete=True)]
    weights = sorted(((k, v["kg"] * KG_TO_LB) for k, v in ctx.fit.get("weight", {}).items()), key=lambda x: x[0])
    start = parse_date(ctx.plan.get("start"))
    wt = []
    for k, v in (ctx.plan.get("weeks") or {}).items():
        if start and v.get("weightLb"):
            wt.append({"weekStart": (start + timedelta(days=7 * (int(k) - 1))).isoformat(), "lb": v["weightLb"]})
    lo = (min(t - timedelta(days=56), start) if start else t - timedelta(days=56)).isoformat()
    return {
        "connected": bool(nut.get("lastSync") or days), "sample": bool(nut.get("sample")),
        "lastSync": nut.get("lastSync"), "lastError": nut.get("lastError"),
        "proteinTarget": target, "hit": round(target * PROTEIN_HIT),
        "today": {"date": t.isoformat(), **_nut_row(t.isoformat(), days.get(t.isoformat())), "logged": t.isoformat() in days,
                  "carbDay": carb, "carbNote": (N.get("carbNotes") or {}).get(carb)},
        "yesterday": _nut_row((t - timedelta(days=1)).isoformat(), days.get((t - timedelta(days=1)).isoformat())),
        "last14": last14,
        "week": {"logged": len(wk_rows), "daysSoFar": (t - ws).days + 1,
                 "proteinHit": sum(1 for r in wk_rows if (r.get("protein") or 0) >= target * PROTEIN_HIT),
                 "avgProtein": rnd(mean([r.get("protein") for r in wk_rows]), 0), "avgKcal": rnd(mean([r.get("kcal") for r in wk_rows]), 0)},
        "avgProtein7": rnd(m_protein_avg(ctx, t), 0), "avgKcal7": rnd(mean([r.get("kcal") for _, r in nut_days(ctx, t - timedelta(days=6), t, complete=True)]), 0),
        "logged7": len(nut_days(ctx, t - timedelta(days=6), t, complete=True)),
        "partial7": len(nut_days(ctx, t - timedelta(days=6), t)) - len(nut_days(ctx, t - timedelta(days=6), t, complete=True)),
        "completeKcal": full,
        "weight": {"avg7": rnd(m_weight_lb(ctx, t), 1), "target": weight_target(ctx, t), "targets": wt,
                   "points": [{"date": k, "v": rnd(v, 1)} for k, v in weights if k >= lo],
                   "lastDate": weights[-1][0] if weights else None},
        "plan": {k: N.get(k) for k in ("meals", "tips", "cook", "carbDays", "lossPerWeekLb")},
    }


def _score(v, green, yellow, higher=True):
    if v is None:
        return None
    if higher:
        return "green" if v >= green else "yellow" if v >= yellow else "red"
    return "green" if v <= green else "yellow" if v <= yellow else "red"


def minimum_week_hit(ctx, ws):
    """Each required session (e.g. Mon lift, Fri run, Sat run) needs its own finished workout of
    that kind on that day or later in the week (a make-up counts, an earlier run doesn't stand in
    for Saturday's long run). status: hit | on_track (nothing missed yet) | missed."""
    req = ctx.plan.get("minimumWeek") or []
    used, items = set(), []
    last = min(ws + timedelta(days=6), ctx.today)
    for dow, cat in req:
        d = ws + timedelta(days=DOW.index(dow))
        dates = sorted({a["date"] for a in ctx.acts_in(d, last, cat)} | {m["date"] for m in ctx.manual_sessions
                       if m["cat"] == cat and d.isoformat() <= m["date"] <= last.isoformat()})
        got = next((x for x in dates if (x, cat) not in used), None)
        if got:
            used.add((got, cat))
        items.append({"dow": dow, "cat": cat, "done": bool(got), "future": d >= ctx.today and not got})
    if not req:
        status = None
    elif all(i["done"] for i in items):
        status = "hit"
    elif ws + timedelta(days=6) < ctx.today:
        status = "missed"
    else:
        status = "on_track"
    return {"status": status, "items": items}


def checkin_week(ctx, ws):
    we = ws + timedelta(days=6)
    end = min(we, ctx.today)
    target = protein_target(ctx)
    manual = ((ctx.manual.get("checkins") or {}).get(ws.isoformat())) or {}
    items = []
    for it in ctx.plan.get("checkin") or []:
        val, score, detail = None, None, None
        a = it.get("auto")
        if a == "sleep":
            val = m_sleep_h(ctx, end, (end - ws).days + 1)
            score = _score(val, 7, 6.5)
            detail = f"{val:.1f} h a night" if val is not None else "No sleep synced"
        elif a == "training":
            adh = week_adherence(ctx, ws)
            if adh["planned"]:
                val = adh["pct"]
                mw = minimum_week_hit(ctx, ws)["status"] == "hit"
                score = "green" if val >= 0.8 else "yellow" if mw or val >= 0.5 else "red"
                # same words as Week by week: optional sessions (Wed walk) never count, upcoming ones do
                detail = f"{adh['hit']} of {adh['total']} planned done" + (f" · {adh['upcoming']} still to come" if adh["upcoming"] else "") + (" · minimum week hit" if mw and val < 0.8 else "")
            else:
                detail = "Nothing planned yet"
        elif a == "protein":
            # today is still being logged, so it only counts once the week is over
            p_end = end if we < ctx.today else ctx.today - timedelta(days=1)
            rows = nut_days(ctx, ws, p_end, complete=True) if p_end >= ws else []
            partial = (len(nut_days(ctx, ws, p_end)) - len(rows)) if p_end >= ws else 0
            if rows:
                hit = sum(1 for _, r in rows if (r.get("protein") or 0) >= target * PROTEIN_HIT)
                val = hit
                score = _score(hit / len(rows), 0.7, 0.4)
                detail = f"{hit} of {len(rows)} fully logged days at about {target} g" + (f" · {partial} partly logged day{'s' if partial != 1 else ''} left out" if partial else "")
            elif partial:
                detail = f"Only partly logged days ({partial}, under {complete_kcal(ctx):,} kcal), so not scored"
            else:
                detail = "Nothing logged in Cronometer"
        elif a == "weight":
            avg, tgt = m_weight_lb(ctx, end), weight_target(ctx, ws)
            if avg is not None and tgt:
                val = avg
                score = _score(avg - tgt, 0.5, 3, higher=False)
                detail = f"{avg:.1f} lb vs {tgt} target"
            else:
                detail = "No weigh-ins this week" if avg is None else "No target this week"
        if it["id"] in ("knee", "energy") and score is None:
            vals = [num((ctx.daily_log.get(d.isoformat()) or {}).get(it["id"])) for d in daterange(ws, end)]
            vals = [v for v in vals if v is not None]
            if vals:
                if it["id"] == "knee":   # plan: any pain above 3/10 is a flag
                    val = max(vals); score = "red" if val > 3 else "yellow" if val == 3 else "green"
                    detail = f"From your daily logs: worst pain {val:g}/10 over {len(vals)} day{'s' if len(vals) != 1 else ''}"
                else:
                    val = sum(vals) / len(vals); score = "green" if val >= 7 else "yellow" if val >= 5 else "red"
                    detail = f"From your daily logs: average {val:.1f}/10 over {len(vals)} day{'s' if len(vals) != 1 else ''}"
        m = manual.get(it["id"])
        if m in ("green", "yellow", "red"):
            score = m  # your own call always wins
        items.append({**it, "value": rnd(val, 2), "score": score, "detail": detail, "manual": m in ("green", "yellow", "red")})
    reds = sum(1 for i in items if i["score"] == "red")
    return {"weekStart": ws.isoformat(), "week": plan_week(ctx, ws), "items": items, "reds": reds,
            "done": we <= ctx.today, "minimumWeek": minimum_week_hit(ctx, ws)}


def build_checkin(ctx):
    t = ctx.today
    ws = week_start(t)
    start = parse_date(ctx.plan.get("start"))
    weeks = [ws - timedelta(days=7 * i) for i in range(0, 5)]
    weeks = [w for w in weeks if not start or w >= week_start(start)]
    return {"isSunday": t.weekday() == 6, "current": checkin_week(ctx, ws),
            "history": [checkin_week(ctx, w) for w in weeks[1:]]}


def build_payload(ctx, goals_cfg, meta):
    cov = coverage(ctx)
    return {
        "meta": {**meta, "today": ctx.today.isoformat(), "coverage": cov,
                 "units": goals_cfg.get("units", {"distance": "mi", "weight": "lb"})},
        "today": build_today(ctx),
        "training": build_training(ctx),
        "progress": build_progress(ctx, goals_cfg),
        "nutrition": build_nutrition(ctx),
        "checkin": build_checkin(ctx),
        "manual": ctx.manual,
        "oura": ctx.dev.summary(),
    }


def print_coverage(rows):
    print("\nData coverage (last 28 days):")
    for r in rows:
        of = f"/{r['of']}" if r["of"] else ""
        flag = "" if r["days"] else "   <- no data"
        print(f"  {r['metric']:<32} {r['days']}{of}{flag}")
