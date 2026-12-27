"""python -m unittest discover tests   (no network, made-up numbers)"""
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dashboard import oura
from dashboard.devices import Devices
from dashboard.stats import Ctx, build_today, eval_goals, eval_metric

T = date(2026, 12, 27)
D = lambda i: (T - timedelta(days=i)).isoformat()


def watch(i, rhr=57, hrv=50, night=True, steps=8000, **k):
    return {"date": D(i), "rhr": rhr, "steps": steps, "stepGoal": 8000, "sleep": {"totalSec": 25000, "score": 80} if night else None,
            "hrv": {"lastNight": hrv, "low": 45, "high": 60} if night else None, **k}


def ring(rhr=53, hrv=58, steps=7000, **k):
    return {"sleep": {"totalSec": 26000}, "sleepScore": 82, "rhr": rhr, "hrv": hrv, "steps": steps, "off": [], "nonWearSec": 0, **k}


def ctx(days, rings, acts=()):
    return Ctx(days, list(acts), {}, {}, {}, {}, T, {"days": rings})


def run(i, start="17:00", mins=40, steps=6000):
    return {"id": i, "date": D(i), "start": start, "cat": "run", "typeKey": "running", "durationSec": mins * 60, "distanceM": 5000, "kcal": 400, "steps": steps}


GOAL = {"goals": [{"id": "rhr", "metric": "rhr", "name": "Resting HR 58 or lower", "baseline": 61, "target": 58, "start": "2026-12-07", "by": "2027-02-28"}]}


class Steps(unittest.TestCase):
    def test_both_worn_is_not_added_up(self):
        c = ctx([watch(1, steps=9000)], {D(1): ring(steps=8500)}, [run(1)])
        self.assertEqual(c.day(D(1))["steps"], 8500)

    def test_run_without_the_ring_is_added_for_the_time_it_was_off(self):
        whole = ring(steps=4000, off=[[f"{D(1)}T16:50", f"{D(1)}T18:00"]])
        half = ring(steps=4000, off=[[f"{D(1)}T17:20", f"{D(1)}T18:00"]])
        self.assertEqual(ctx([watch(1, night=False, steps=6100)], {D(1): whole}, [run(1)]).day(D(1))["steps"], 10000)
        self.assertEqual(ctx([watch(1, night=False, steps=6100)], {D(1): half}, [run(1)]).day(D(1))["steps"], 7000)

    def test_ring_off_for_hours_falls_back_to_the_watch(self):
        c = ctx([watch(1, steps=9000)], {D(1): ring(steps=1200, nonWearSec=9 * 3600)})
        self.assertEqual((c.day(D(1))["steps"], c.day(D(1))["src"]["steps"]), (9000, "garmin"))

    def test_workout_only_watch_is_not_a_whole_day(self):
        c = ctx([watch(1, night=False, steps=6000), watch(0, night=False, steps=600)], {D(3): ring()})
        self.assertIsNone(c.day(D(1))["steps"])
        self.assertEqual((c.day(D(0))["steps"], c.day(D(0))["stepsPartial"]), (600, True))


class Signals(unittest.TestCase):
    def test_source_says_both_when_a_workout_is_added(self):
        off = ring(steps=4000, off=[[f"{D(1)}T16:50", f"{D(1)}T18:00"]])
        self.assertEqual(ctx([watch(1, night=False)], {D(1): off}, [run(1)]).day(D(1))["src"]["steps"], "both")
        self.assertEqual(ctx([watch(1)], {D(1): ring()}, [run(1)]).day(D(1))["src"]["steps"], "oura")

    def test_temperature_reaches_the_verdict(self):
        def level(temp):
            return build_today(ctx([watch(0, night=False)], {D(0): ring(tempC=temp)}))["verdict"]["level"]
        self.assertEqual([level(t) for t in (0.1, 0.6, 1.2)], ["ready", "mostly", "ease"])

    def test_resilience_since(self):
        lv = ["solid", "solid", "adequate", "adequate"]
        r = ctx([], {D(i): ring(resilience=v) for i, v in enumerate(lv)}).dev.resilience()
        self.assertEqual(r, {"level": "solid", "since": D(1), "before": "adequate"})


class Scales(unittest.TestCase):
    def build(self, both, alone):
        n = both + alone
        days = [watch(i) for i in range(n, n + 60)] + [watch(i, night=i >= alone, rhr=57 if i >= alone else 62) for i in range(n)]
        return ctx(days, {D(i): ring() for i in range(n)})

    def test_no_ring_changes_nothing(self):
        c = ctx([watch(i) for i in range(30)], {})
        self.assertFalse(c.dev.active)
        self.assertEqual(eval_metric(c, "rhr", T), 57)
        self.assertEqual(eval_goals(c, GOAL)[0]["target"], 58)

    def test_watch_scale_until_enough_pairs(self):
        c = self.build(3, 0)
        self.assertEqual(eval_metric(c, "rhr", T), 57)
        self.assertEqual(eval_goals(c, GOAL)[0]["target"], 58)

    def test_goal_waits_when_there_is_nothing_fair_to_grade(self):
        g = eval_goals(self.build(3, 10), GOAL)[0]
        self.assertEqual((g["status"], g["pct"], g["target"]), ("comparing", None, 58))

    def test_conversion_leaves_no_jump(self):
        c = self.build(8, 12)
        self.assertEqual(c.dev.offset, {"rhr": -4, "hrv": 8})
        self.assertEqual({eval_metric(c, "rhr", T - timedelta(days=i)) for i in range(0, 60, 5)}, {53})
        g = eval_goals(c, GOAL)[0]
        self.assertEqual(g["name"], "Resting HR 54 or lower")
        self.assertEqual((g["target"], g["baseline"], g["status"], g["trend"]), (54, 57, "achieved", "flat"))

    def test_never_overlapping_never_mixes(self):
        c = self.build(0, 30)
        self.assertEqual(eval_metric(c, "rhr", T), 53)
        self.assertIsNone(eval_metric(c, "rhr", T - timedelta(days=40)))
        self.assertEqual(eval_goals(c, GOAL)[0]["status"], "comparing")

    def test_watch_resting_hr_without_a_night_is_ignored(self):
        c = ctx([watch(1, night=False, rhr=62), watch(3)], {D(2): ring()})
        self.assertIsNone(c.day(D(1))["rhr"])


class Fetch(unittest.TestCase):
    def test_normalize(self):
        rows = {"sleep": [{"type": "late_nap", "day": D(0), "total_sleep_duration": 30000},
                          {"type": "long_sleep", "day": D(0), "total_sleep_duration": 25000, "lowest_heart_rate": 51, "average_hrv": 60,
                           "bedtime_start": f"{D(1)}T23:10:00-08:00", "bedtime_end": f"{D(0)}T06:50:00-08:00"},
                          {"type": "long_sleep", "day": D(20), "total_sleep_duration": 25000}],
                "daily_activity": [{"day": D(0), "steps": 5000, "timestamp": f"{D(0)}T04:00:00-08:00", "class_5_min": "11" + "0" * 12 + "33"}],
                "daily_readiness": [{"day": D(0), "score": 72, "temperature_deviation": 0.6}],
                "daily_spo2": [{"day": D(0), "spo2_percentage": {"average": 97.4}}, {"day": D(1), "spo2_percentage": None}],
                "daily_cardiovascular_age": [{"day": D(0), "vascular_age": 33}], "daily_sleep": [{"day": D(0), "score": 80}]}
        asked = []

        def get(tok, path, a, b):
            asked.append((a, b))
            if path == "daily_stress":
                raise oura.Refused("no")
            if path == "daily_resilience":
                raise oura.OuraError("down")
            return rows[path]
        out, refused = oura.collect("t", T - timedelta(days=13), T, get)
        self.assertEqual(list(out), [D(0)])
        self.assertEqual((out[D(0)]["sleep"]["totalSec"], out[D(0)]["rhr"]), (25000, 51))
        self.assertEqual(out[D(0)]["off"], [[f"{D(0)}T04:10", f"{D(0)}T05:10"]])
        self.assertEqual(out[D(0)]["sleep"]["end"] % 86400000, (6 * 60 + 50) * 60000)
        self.assertEqual((out[D(0)]["tempC"], out[D(0)]["spo2"], out[D(0)]["cardioAge"]), (0.6, 97.4, 33))
        self.assertEqual(refused, ["daytime stress"])  # a passing failure is not a missing permission
        self.assertTrue(all(b == T + timedelta(days=1) for _, b in asked))

    def test_sign_in_system_comes_from_the_address(self):
        a = "http://localhost/oura?code=x&state=dashboard"
        self.assertEqual(oura.server_from(a + "&iss=https%3A%2F%2Fmoi.ouraring.com%2Foauth%2Fv2%2Fext%2Foauth-anonymous"), "new")
        self.assertEqual(oura.server_from(a), "old")
        self.assertEqual(oura.server_from("x"), "new")

    def test_code_from(self):
        self.assertEqual(oura.code_from("http://localhost/oura?code=AB%2FC&scope=daily&state=dashboard"), "AB/C")
        self.assertEqual(oura.code_from(" ABC "), "ABC")
        with self.assertRaises(oura.OuraError):
            oura.code_from("http://localhost/oura?error=access_denied")


class Token(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        env = mock.patch.dict(os.environ, {"OURA_CLIENT_ID": "id", "OURA_CLIENT_SECRET": "s3cret"})
        env.start(); self.addCleanup(env.stop)

    def test_encrypted_and_renewed_once(self):
        oura.save_token(self.dir, {"access": "acc-1", "refresh": "ref-1", "server": "new", "expires": time.time() + 3 * 86400})
        with open(oura._token_path(self.dir), "rb") as f:
            self.assertNotIn(b"ref-1", f.read())
        new = {"access": "acc-2", "refresh": "ref-2", "expires": time.time() + 30 * 86400}
        with mock.patch.object(oura, "_token_request", return_value=new) as req:
            self.assertTrue(oura.renew(self.dir))
            self.assertFalse(oura.renew(self.dir))
        req.assert_called_once()
        self.assertEqual(req.call_args[0][0]["refresh_token"], "ref-1")
        self.assertEqual(req.call_args[0][1], "new")
        self.assertEqual(oura.load_token(self.dir)["refresh"], "ref-2")

    def test_public_repository_is_refused(self):
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "OURA_PRIVATE_OK": ""}), mock.patch.object(oura, "collect") as c:
            self.assertEqual(oura.refresh(self.dir, T), {})
        c.assert_not_called()
        self.assertEqual(os.listdir(self.dir), [])

    def test_failure_keeps_cached_days(self):
        oura.save_token(self.dir, {"access": "a", "refresh": "r", "expires": time.time() + 99999999})
        with open(os.path.join(self.dir, "oura.json"), "w") as f:
            json.dump({"days": {D(3): ring()}}, f)
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": ""}), mock.patch.object(oura, "collect", side_effect=oura.OuraError(oura.RECONNECT)):
            c = oura.refresh(self.dir, T)
        self.assertEqual((list(c["days"]), c["lastError"]), ([D(3)], oura.RECONNECT))


if __name__ == "__main__":
    unittest.main()
