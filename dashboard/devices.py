"""One set of daily numbers from two devices.

Oura is worn all day; the Garmin watch only for workouts. From the first Oura night on:

- Steps, sleep, readiness and calories come from Oura. The two step counts are never added together.
  The one thing added is a Garmin workout done while the ring was off, and only for the minutes it was off.
- Garmin's all-day numbers count only on days the watch was also worn overnight. Without a night on the
  wrist Garmin still reports a resting HR, but it reads several beats too high.
- Resting HR and HRV differ between devices, so they are never mixed as they are. Nights with both devices
  give the usual difference. Until there are enough of those, trends and goals stay on the watch's readings;
  after that, older Garmin nights are converted, and a new device can't look like a change in fitness.
"""
import statistics
from datetime import datetime, timedelta

from .util import num

PAIRS_NEEDED = 7        # nights with both devices before their difference is trusted
SWITCH_ANYWAY = 28      # with this many Oura nights, trends move to Oura even if the devices never overlapped
RANGE_NIGHTS = 14       # Oura nights needed for a normal HRV range
RING_OFF_LONG = 4 * 3600
SCALED = ("rhr", "hrv")
FOOT_CATS = ("run", "walk")


def _off_share(act, spans):
    """How much of a workout (0-1) happened with the ring off."""
    dur = act.get("durationSec") or 0
    try:
        a = datetime.fromisoformat(f"{act['date']}T{act['start'].zfill(5)}")
    except (KeyError, ValueError, AttributeError):
        return 0
    if not dur:
        return 0
    b, off = a + timedelta(seconds=dur), 0
    for s, e in spans or []:
        off += max(0, (min(b, datetime.fromisoformat(e)) - max(a, datetime.fromisoformat(s))).total_seconds())
    return min(1, off / dur)


def _act_steps(a):
    if num(a.get("steps")) is not None:
        return a["steps"]
    if a["cat"] in FOOT_CATS and a.get("cadence") and a.get("durationSec"):
        return a["cadence"] * (a.get("movingSec") or a["durationSec"]) / 60
    return 0


def _garmin_night(rec):
    return bool(rec.get("sleep"))


class Devices:
    """Combines the daily records in place and answers questions about which device a number came from."""

    def __init__(self, days, acts, oura, today):
        self.today = today
        od = {d: r for d, r in ((oura or {}).get("days") or {}).items() if d <= today.isoformat()}
        self.nights = sorted(d for d, r in od.items() if r.get("sleep"))
        self.active = bool(self.nights)
        self.start = self.nights[0] if self.active else None
        self.last_error = (oura or {}).get("lastError")
        self.last_sync = (oura or {}).get("lastSync")
        self.sample = bool((oura or {}).get("sample"))
        self.refused = (oura or {}).get("refused") or []
        self.oura_days = od
        self.offset, self.pairs, self.scale = {}, {}, {}
        self.days = {r["date"]: dict(r) for r in days}
        if not self.active:
            return
        for r in self.days.values():  # what the watch itself measured, kept for the comparison
            night = _garmin_night(r)
            r["watch"] = {"rhr": r.get("rhr"), "hrv": (r.get("hrv") or {}).get("lastNight"), "night": night}
        for key in SCALED:
            diffs = [od[d][key] - self.days[d]["watch"][key] for d in self.nights
                     if num(od[d].get(key)) is not None and d in self.days and self.days[d]["watch"]["night"]
                     and num(self.days[d]["watch"][key]) is not None]
            self.pairs[key] = len(diffs)
            if len(diffs) >= PAIRS_NEEDED:
                self.offset[key] = round(statistics.median(diffs), 1)
            self.scale[key] = "oura" if key in self.offset or len(self.nights) >= SWITCH_ANYWAY else "garmin"
        by_day = {}
        for a in acts:
            by_day.setdefault(a["date"], []).append(a)
        d = datetime.fromisoformat(self.start).date()
        while d <= today:
            ds = d.isoformat()
            if ds in self.days or ds in od:
                self.days[ds] = self._combine(self.days.get(ds) or {"date": ds, "watch": {"rhr": None, "hrv": None, "night": False}},
                                              od.get(ds) or {}, by_day.get(ds) or [])
            d += timedelta(days=1)
        goal = None
        for ds in sorted(self.days):  # a day without the watch has no step goal of its own: keep the last one
            goal = self.days[ds].get("stepGoal") or goal
            self.days[ds]["stepGoal"] = goal

    def _combine(self, g, o, acts):
        r, src = dict(g), {}
        worn = g["watch"]["night"]
        if not worn:
            for k in ("rhr", "hrv", "readiness", "stressAvg", "stressHighSec", "bbHigh", "bbLow", "bbNow", "bbWake", "bbCharged", "bbDrained", "floors"):
                r[k] = None
        if o.get("sleep"):
            r["sleep"] = {**o["sleep"], "score": o.get("sleepScore")}
            r["rhr"], r["hrv"] = o.get("rhr"), {"lastNight": o["hrv"]} if num(o.get("hrv")) is not None else None
            src["night"] = "oura"
        elif worn:
            src["night"] = "garmin"
        if o.get("readiness"):
            r["readiness"] = {"morning": o["readiness"], "latest": None}
            src["readiness"] = "oura"
        elif worn and g.get("readiness"):
            src["readiness"] = "garmin"
        if o.get("stress"):
            r["ouraStress"] = o["stress"]
            r["stressAvg"] = r["stressHighSec"] = None
        for k in ("tempC", "spo2"):
            r[k] = o.get(k)
        if num(o.get("steps")) is not None:
            shares = [(a, _off_share(a, o.get("off"))) for a in acts]
            extra = round(sum(_act_steps(a) * s for a, s in shares))
            r["steps"], r["stepsAdded"] = o["steps"] + extra, extra
            src["steps"] = "both" if extra else "oura"
            if (o.get("nonWearSec") or 0) >= RING_OFF_LONG and (g.get("steps") or 0) > r["steps"]:
                r["steps"], r["stepsAdded"], src["steps"] = g["steps"], 0, "garmin"  # ring off for hours: the watch saw more
            if num(o.get("activeKcal")) is not None:
                r["activeKcal"] = o["activeKcal"] + round(sum((a.get("kcal") or 0) * s for a, s in shares))
                src["activeKcal"] = "both" if r["activeKcal"] != o["activeKcal"] else "oura"
            if num(o.get("distanceM")) is not None:
                r["distanceM"] = o["distanceM"] + round(sum((a.get("distanceM") or 0) * s for a, s in shares))
                src["distanceM"] = "both" if r["distanceM"] != o["distanceM"] else "oura"
        elif not worn:
            # only a workout's worth of steps: fine to show for today so far, wrong as a whole past day
            r["stepsPartial"] = True
            if r["date"] != self.today.isoformat():
                r["steps"] = r["activeKcal"] = r["distanceM"] = None
        r["src"] = src
        return r

    # ---- slow-moving Oura measures

    def resilience(self):
        """The latest level, and since when it has been that."""
        xs = [(d, r["resilience"]) for d, r in sorted(self.oura_days.items()) if r.get("resilience")]
        if not xs or (self.today - datetime.fromisoformat(xs[-1][0]).date()).days > 14:
            return None
        since, level = xs[-1]
        for d, v in reversed(xs):
            if v != level:
                break
            since = d
        before = next((v for d, v in reversed(xs) if d < since), None)
        return {"level": level, "since": since, "before": before}

    def cardio_age(self):
        return [{"date": d, "v": r["cardioAge"]} for d, r in sorted(self.oura_days.items()) if num(r.get("cardioAge")) is not None]

    # ---- which device

    def src(self, rec, what):
        return ((rec or {}).get("src") or {}).get(what) or "garmin"

    def reading(self, rec, key, scale):
        """Resting HR or HRV for one day on one device's scale, or None when it can't be said fairly."""
        if not rec:
            return None
        w = rec.get("watch") or {}
        if scale == "garmin":
            return w.get(key) if rec["date"] < self.start or w.get("night") else None
        if self.src(rec, "night") == "oura":
            return rec.get("rhr") if key == "rhr" else (rec.get("hrv") or {}).get("lastNight")
        if key in self.offset and w.get("night") and num(w.get(key)) is not None:
            return round(w[key] + self.offset[key], 1)
        return None

    def hrv_range(self, before):
        """Your normal Oura HRV: average give or take one standard deviation over the last 60 nights before a day."""
        lo = (before - timedelta(days=60)).isoformat()
        xs = [self.days[d]["hrv"]["lastNight"] for d in self.nights if lo <= d < before.isoformat() and self.days[d].get("hrv")]
        if len(xs) < RANGE_NIGHTS:
            return None, None, len(xs)
        m, sd = statistics.mean(xs), statistics.pstdev(xs)
        return round(m - sd), round(m + sd), len(xs)

    def summary(self):
        return {"active": self.active, "start": self.start, "lastNight": self.nights[-1] if self.active else None,
                "nights": len(self.nights), "pairs": self.pairs.get("rhr", 0), "pairsNeeded": PAIRS_NEEDED,
                "offset": self.offset, "scale": self.scale, "lastError": self.last_error, "lastSync": self.last_sync, "refused": self.refused, "sample": self.sample}
