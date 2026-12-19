"""Purifier advice from synthetic Core states, without a service registry."""

from datetime import datetime
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from homeassistant.components.fan import FanEntityFeature
from homeassistant.core import Context, State

from custom_components.home_aware.air_corrections import AirCorrections

PURIFIER = "fan.filter"
POWER = FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF
VARIABLE = POWER | FanEntityFeature.SET_SPEED


def fan(pct, context=None, *, features=VARIABLE, eid=PURIFIER, **attrs):
    return State(eid, "on" if pct else "off", {"supported_features": features, "percentage": pct, **attrs},
                 context=context)


class TestAirCorrections(unittest.TestCase):
    def setUp(self):
        self.clock = datetime.fromisoformat("2026-03-01T12:00:00-06:00").timestamp()
        self.user = Context(user_id="operator")
        self.states = {}
        hass = SimpleNamespace(states=self.states, config=SimpleNamespace(time_zone="America/Chicago"))
        self.cfg = {"purifier": PURIFIER, "pm_target": 10, "sleep_speed": "low", "sleep_exception": 40}
        self.room = SimpleNamespace(hass=hass, cfg=self.cfg, now=lambda: self.clock, saved={}, save=Mock(), update=Mock())
        self.advice = AirCorrections(self.room)

    def automatic(self, pct=100, reading=24, regime="awake", *, delay=0, **attrs):
        self.advice.automatic(regime, reading, self.cfg["pm_target"], self.cfg.get("sleep_exception", 0))
        self.states[PURIFIER] = fan(pct, **attrs)
        if delay is not None:
            self.clock += delay
            self.advice.confirmed(self.states[PURIFIER])

    def called(self, service, context, domain="fan", **params):
        self.advice.called({"domain": domain, "service": service, "service_data": params}, context)

    def change(self, pct, context=None, **attrs):
        old = self.states[PURIFIER]
        new = self.states[PURIFIER] = fan(pct, context, **attrs)
        self.advice.manual(old, new)

    def advance(self, seconds):
        self.clock += seconds
        self.advice.tick()

    def settle(self, before, after, reading, regime="awake", **attrs):
        self.automatic(before, reading, regime, **attrs)
        self.change(after, self.user, **attrs)
        self.advance(120)

    def test_one_vote_per_local_date_median_reload_and_expiry(self):
        initial = dict(self.cfg)
        self.clock = datetime.fromisoformat("2026-03-01T23:59:00-06:00").timestamp()
        self.settle(66, 100, 15)  # settles after midnight but counts for March 1
        self.settle(66, 100, 16)
        self.settle(66, 100, 17)
        self.assertEqual(self.advice.suggestions, [])
        self.advance(86400)
        self.automatic(66, 16)
        self.change(0, self.user)
        self.advance(60)
        self.change(100, self.user)
        self.advance(119)
        self.assertEqual(self.advice.suggestions, [])
        self.advance(1)
        self.assertEqual(self.advice.suggestions, [
            {"setting": "pm_target", "current": 10, "target": 8, "unit": "µg/m³", "observations": 3},
        ])
        self.assertEqual(self.cfg, initial)
        rows = self.room.saved["air_corrections"]
        self.assertEqual([row["day"] for row in rows], ["2026-03-01", "2026-03-02", "2026-03-03"])
        self.assertTrue(all(set(row) == {"day", "setting", "target"} for row in rows))
        self.room.saved = json.loads(json.dumps(self.room.saved))
        self.assertEqual(AirCorrections(self.room).suggestions, self.advice.suggestions)
        self.advance(11 * 86400)
        self.assertTrue(self.advice.suggestions)
        self.advance(86400)
        self.assertEqual(self.advice.suggestions, [])
        self.assertEqual(len(self.room.saved["air_corrections"]), 2)

    def test_dropped_context_requires_a_matching_call_and_feedback(self):
        for _ in range(3):
            self.automatic(100, 20)
            self.called("set_percentage", self.user, percentage=33)
            self.advance(1)
            self.change(34)  # device rounds up a third
            self.advance(120)
            self.advance(86400)
        self.assertEqual(self.advice.suggestions, [
            {"setting": "pm_target", "current": 10, "target": 17, "unit": "µg/m³", "observations": 3},
        ])
        self.room.saved["corrections"] = [{"setting": "bedtime_brightness"}]
        self.automatic()
        self.change(33, self.user)
        self.room.save.reset_mock()
        self.advice.clear()
        self.advance(120)
        self.room.save.assert_called_once_with()
        self.room.saved = json.loads(json.dumps(self.room.saved))
        self.assertEqual(self.room.saved, {"corrections": [{"setting": "bedtime_brightness"}]})
        self.assertEqual(AirCorrections(self.room).suggestions, [])
        self.assertEqual(self.advice.suggestions, [])

    def test_last_eligible_override_can_settle_after_the_window(self):
        for _ in range(3):
            self.automatic(33, 10.2, delay=15)
            self.advance(600)
            self.called("turn_off", self.user)
            self.change(0)
            self.advance(120)
            self.advance(86400)
        self.assertEqual(self.advice.suggestions, [
            {"setting": "pm_target", "current": 10, "target": 13, "unit": "µg/m³", "observations": 3},
        ])

    def test_independent_cap_and_exception_votes(self):
        for _ in range(3):
            self.settle(33, 66, 28, "sleep")
            self.settle(100, 33, 45, "sleep_exception")
            self.advance(86400)
        self.assertEqual(self.advice.suggestions, [
            {"setting": "sleep_exception", "current": 40, "target": 57, "unit": "µg/m³", "observations": 3},
            {"setting": "sleep_speed", "current": "low", "target": "medium", "unit": "", "observations": 3},
        ])
        self.advice.invalidate()
        self.assertEqual(len(self.advice.suggestions), 2)
        self.settle(33, 0, 30, "sleep")
        self.assertEqual([s["setting"] for s in self.advice.suggestions], ["sleep_exception"])

    def test_off_and_binary_power_edges(self):
        del self.cfg["sleep_speed"], self.cfg["sleep_exception"]  # unmigrated room
        for _ in range(3):
            self.automatic(33, 22, "sleep")
            self.called("turn_off", self.user, domain="homeassistant")
            self.change(0)
            self.advance(120)
            self.settle(0, 100, 8, features=POWER)
            self.advance(86400)
        self.assertEqual(self.advice.suggestions, [
            {"setting": "pm_target", "current": 10, "target": 8, "unit": "µg/m³", "observations": 3},
            {"setting": "sleep_speed", "current": "low", "target": "off", "unit": "", "observations": 3},
        ])

    def test_target_stays_below_exception_and_conflicts_veto_the_day(self):
        self.cfg["sleep_exception"] = 17
        for _ in range(3):
            self.advance(86400)
            self.settle(100, 33, 20)
        self.assertEqual(self.advice.suggestions[0]["target"], 16)
        self.settle(66, 100, 16)
        self.settle(100, 33, 20)
        self.assertEqual(self.advice.suggestions, [])

    def test_no_weak_unreachable_or_ineffective_advice(self):
        for before, after, reading, regime, exception in (
            (66, 100, 19, "awake", 40),  # delta of only one
            (33, 66, 10, "sleep", 40),  # raising the cap would not increase demand
            (100, 33, 500, "awake", 0),  # still high at maximum target
            (100, 33, 500, "sleep_exception", 40),
            (100, 33, 497, "sleep_exception", 496),  # cannot raise it by five
            (66, 100, 16, "sleep_exception", 15),  # faster is not a vote to raise the exception
            (0, 100, 0, "awake", 40),
        ):
            with self.subTest(reading=reading, regime=regime):
                self.advice.clear()
                self.cfg["sleep_exception"] = exception
                for _ in range(3):
                    self.settle(before, after, reading, regime)
                    self.advance(86400)
                self.assertEqual(self.advice.suggestions, [])

    def test_unconfirmed_stale_unsettled_or_unrelated_changes_are_not_votes(self):
        for regime, reading in (("preclean", 24), ("cooking", 24), ("awake", None), (None, 24)):
            self.settle(100, 33, reading, regime)
        for delay in (None, 16):
            self.automatic(delay=delay)
            self.change(33, self.user)
            self.advance(120)
        self.automatic()
        self.clock += 601
        self.change(33, self.user)
        self.advance(120)
        self.automatic()
        self.change(33, self.user)
        self.states[PURIFIER] = fan(66)
        self.advance(120)
        self.automatic()
        self.change(33, self.user)
        self.advice.invalidate()
        self.advance(120)
        self.automatic()
        self.change(33, self.user, eid="fan.other")
        self.advance(120)
        self.automatic()
        self.change(33, self.user, preset_mode="auto")
        self.advance(120)
        self.assertFalse(self.room.saved.get("air_corrections"))

    def test_no_credit_for_anonymous_automation_scene_or_conflicting_feedback(self):
        child = Context(user_id="operator", parent_id=self.user.id)
        for context in (None, child):
            self.automatic()
            self.change(33, context)
            self.advance(120)
        for domain, service, context, params in (
            ("fan", "set_percentage", Context(), {"percentage": 33}),
            ("fan", "set_percentage", child, {"percentage": 33}),
            ("fan", "set_preset_mode", self.user, {"preset_mode": "low"}),
            ("scene", "apply", self.user, {}),
        ):
            self.automatic()
            self.change(66, self.user)
            self.called(service, context, domain, **params)
            self.change(33, self.user)
            self.advance(120)
        for delay, feedback, context in ((1, 66, None), (16, 33, None), (1, 33, child)):
            self.automatic()
            self.called("set_percentage", self.user, percentage=33)
            self.clock += delay
            self.change(feedback, context)
            self.advance(120)
        self.automatic()
        self.called("turn_off", self.user)
        self.advance(120)
        self.assertFalse(self.room.saved.get("air_corrections"))
