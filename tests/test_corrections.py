"""Lighting suggestions from synthetic HA feedback at a fixed local clock."""

from datetime import datetime
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from homeassistant.core import Context, State

from custom_components.home_aware.common import Action
from custom_components.home_aware.const import DEFAULTS
from custom_components.home_aware.corrections import Corrections
from test_entry import LIGHT, MODES


class TestCorrections(unittest.TestCase):
    def setUp(self):
        self.states = {"sun.sun": State("sun.sun", "above_horizon", {"elevation": 40})}
        self.clock = datetime.fromisoformat("2026-03-01T12:00:00-06:00").timestamp()
        cfg = {**DEFAULTS, "lights": [LIGHT], "scenes": ["scene.read"],
               "night_brightness": 20, "bedtime_brightness": 10, "bedtime_kelvin": 2200}
        hass = SimpleNamespace(states=self.states, config=SimpleNamespace(time_zone="America/Chicago"))
        self.room = SimpleNamespace(hass=hass, cfg=cfg, now=lambda: self.clock, saved={}, bulbs=(LIGHT,),
                                    save=Mock(), update=Mock())
        self.advice = Corrections(self.room)
        self.user = Context(user_id="operator")

    def automatic(self, pct=100, kelvin=4500, bedtime=False, confirm=True):
        command = Action("light.turn_on", (LIGHT,), {"brightness_pct": pct, "color_temp_kelvin": kelvin})
        self.advice.automatic(command, bedtime)
        self.auto = State(LIGHT, "on", {**MODES, "brightness": round(255 * pct / 100), "color_temp_kelvin": kelvin})
        self.states[LIGHT] = self.auto
        if confirm:
            self.advice.confirmed(self.auto)

    def change(self, pct, kelvin=4500, context=None):
        old = self.states[LIGHT]
        attrs = {**MODES, "brightness": round(255 * pct / 100), "color_temp_kelvin": kelvin}
        new = State(LIGHT, "on" if pct else "off", attrs, context=context)
        self.states[LIGHT] = new
        self.advice.manual(LIGHT, old, new)

    def advance(self, seconds):
        self.clock += seconds
        self.advice.tick()

    def test_last_slider_position_one_vote_per_day_and_no_retuning(self):
        initial = dict(self.room.cfg)
        for pct in (35, 50, 70):
            self.automatic()
            self.change(pct, 3500, self.user)
            self.advance(120)
        self.advance(86400)
        self.automatic()
        self.change(75, 3600, self.user)
        self.advance(86400)
        self.assertEqual(self.advice.suggestions, [])
        self.automatic()
        self.change(20, 2800, self.user)
        self.advance(60)
        self.change(72, 3550, self.user)
        self.advance(119)
        self.assertEqual(self.advice.suggestions, [])
        self.advance(1)
        self.assertEqual(self.advice.suggestions, [
            {"setting": "day_brightness", "current": 100, "target": 72, "unit": "%", "observations": 3},
            {"setting": "day_kelvin", "current": 4500, "target": 3550, "unit": "K", "observations": 3},
        ])
        self.assertEqual(self.room.cfg, initial)
        self.room.saved = json.loads(json.dumps(self.room.saved))
        self.assertEqual(Corrections(self.room).suggestions, self.advice.suggestions)
        self.advance(12 * 86400)
        self.assertEqual(self.advice.suggestions, [])

    def test_anonymous_button_and_dropped_service_context_need_feedback(self):
        for _ in range(2):
            self.automatic()
            self.advice.button()
            self.change(60)
            self.advance(86400)
        self.automatic()
        self.advice.called({LIGHT}, {"domain": "light", "service": "turn_on", "service_data": {"brightness_pct": 60}},
                           self.user)
        self.advance(1)
        self.assertEqual(self.advice.suggestions, [])
        self.states[LIGHT] = State(LIGHT, "on", MODES)
        self.advice.manual(LIGHT, self.auto, self.states[LIGHT])
        self.change(60)
        self.advance(120)
        self.assertEqual(self.advice.suggestions[0]["target"], 60)
        self.automatic()
        self.change(25, context=self.user)
        self.advice.clear()
        self.advance(120)
        self.assertFalse(self.room.saved.get("corrections"))
        self.assertEqual(Corrections(self.room).suggestions, [])
        self.assertEqual(self.advice.suggestions, [])

    def test_no_learning_from_partial_power_off_stale_or_unattributed_feedback(self):
        self.automatic(confirm=False)
        self.advice.confirmed(State(LIGHT, "on", MODES))
        self.change(50, context=self.user)
        self.advance(120)
        self.automatic()
        self.change(50, context=self.user)
        self.change(0, context=self.user)
        self.advance(120)
        self.automatic()
        self.change(50, context=self.user)
        self.advice.manual(LIGHT, self.states[LIGHT], None)
        self.advance(120)
        self.automatic()
        self.advance(601)
        self.change(50, context=self.user)
        self.advance(120)
        self.automatic()
        self.advice.button()
        self.change(50, context=self.auto.context)
        self.advance(120)
        self.automatic()
        self.advice.button()
        self.advance(16)
        self.change(50)
        self.advance(120)
        self.automatic()
        self.change(50, context=Context(user_id="operator", parent_id=self.user.id))
        self.advance(120)
        self.assertFalse(self.room.saved.get("corrections"))

    def test_scene_or_other_writer_cancels_provisional_evidence(self):
        for ids, domain, service, args, context in (
            ({"scene.read"}, "scene", "turn_on", {"entity_id": "scene.read"}, self.user),
            ({LIGHT}, "scene", "apply", {}, self.user),
            ({LIGHT}, "light", "turn_on", {}, Context()),
            ({LIGHT}, "light", "turn_off", {}, self.user),
        ):
            with self.subTest(service=service):
                self.automatic()
                self.advice.button()
                self.change(80)
                self.advice.called(ids, {"domain": domain, "service": service, "service_data": args}, context)
                self.change(60, context=self.user)
                self.advance(120)
                self.assertFalse(self.room.saved.get("corrections"))

    def test_contexts_stay_separate_and_a_mixed_curve_recommends_the_endpoint(self):
        self.states["sun.sun"] = State("sun.sun", "above_horizon", {"elevation": 9.75})
        for _ in range(2):
            self.automatic(80, 3925)
            self.change(65, 3925, self.user)
            self.advance(86400)
        self.automatic(10, 2200, bedtime=True)
        self.change(30, 2200, self.user)
        self.advance(86400)
        self.assertFalse(self.advice.suggestions)
        self.automatic(80, 3925)
        self.change(65, 3925, self.user)
        self.advance(120)
        self.assertEqual(self.advice.suggestions, [
            {"setting": "day_brightness", "current": 100, "target": 80, "unit": "%", "observations": 3},
        ])

    def test_small_or_contradictory_corrections_do_not_advise(self):
        for pct, kelvin in ((30, 2200), (18, 2600), (5, 2300), (20, 2260)):
            self.automatic(10, 2200, bedtime=True)
            self.change(pct, kelvin, self.user)
            self.advance(86400)
        self.assertFalse(self.advice.suggestions)
