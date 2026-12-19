"""Room evidence, sleep and stay gates at explicit local dates."""

from datetime import date, datetime
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from homeassistant.core import State

from custom_components.home_aware.awareness import Awareness
from custom_components.home_aware.const import DEFAULTS
from custom_components.home_aware.lighting import light_plan
from custom_components.home_aware.room import Room
from test_entry import BUTTON, LIGHT, MODES, MOTION

DOOR = "binary_sensor.door"
TASK = "switch.task"
BED = "binary_sensor.bed"
PLAYER = "media_player.sound"
STAY = "input_boolean.tonight"
PRIOR = "input_boolean.last_night"
WAKE = date(2026, 3, 8)


class States(dict):
    def is_state(self, eid, state):
        return eid in self and self[eid].state == state


class TestAwareness(unittest.TestCase):
    def setUp(self):
        self.at("2026-03-07T20:00:00-06:00")
        self.states = States({MOTION: State(MOTION, "off"), BED: State(BED, "off")})
        hass = SimpleNamespace(states=self.states, config=SimpleNamespace(time_zone="America/Chicago"))
        cfg = {**DEFAULTS, "presence": [MOTION], "lights": [LIGHT]}
        self.room = SimpleNamespace(cfg=cfg, hass=hass, now=lambda: self.clock, occupied=False, saved={}, save=Mock())
        self.room.signal = Room.signal.__get__(self.room)

    def at(self, iso):
        self.clock = datetime.fromisoformat(iso).timestamp()

    def start(self, **options):
        self.room.cfg.update(options)
        self.awareness = Awareness(self.room)

    def change(self, eid, state, **attrs):
        old = self.states.get(eid)
        self.states[eid] = new = State(eid, state, attrs)
        self.awareness.changed(eid, old, new)

    def test_preclean_uses_elapsed_time_at_clock_changes(self):
        self.start(bedtime="03:05:00", night_end="08:00:00")
        self.at("2026-03-08T01:34:59-06:00")
        self.assertFalse(self.awareness.before_bedtime(30))
        self.at("2026-03-08T01:35:00-06:00")
        self.assertTrue(self.awareness.before_bedtime(30))
        self.start(bedtime="02:05:00", night_end="08:00:00")
        self.assertFalse(self.awareness.before_bedtime(60))  # Clock skips this bedtime.
        self.at("2026-11-01T01:35:00-05:00")
        self.assertFalse(self.awareness.before_bedtime(30))
        self.at("2026-11-01T01:35:00-06:00")
        self.assertTrue(self.awareness.before_bedtime(30))
        self.start(bedtime="01:55:00", night_end="08:00:00")
        self.assertFalse(self.awareness.before_bedtime(30))  # First occurrence passed.

    def test_sustain_never_starts_occupancy_or_extends_itself(self):
        self.start(pulse=[DOOR], sustain=[TASK], activity_limit=2)
        self.change(TASK, "on")
        self.change(DOOR, "on")  # First report is not an opening.
        self.assertFalse(self.awareness.presence())
        self.change(DOOR, "off")
        self.change(DOOR, "on")
        self.assertTrue(self.awareness.presence())
        self.room.occupied = True
        self.clock += 90
        self.awareness.tick()
        self.change(DOOR, "on", battery=80)
        self.assertTrue(self.awareness.presence())
        self.clock += 30
        self.awareness.tick()
        self.assertFalse(self.awareness.presence())
        self.change(MOTION, "on")
        self.clock += 300
        self.change(MOTION, "off")
        self.assertTrue(self.awareness.presence())
        self.change(TASK, "unavailable")
        self.assertFalse(self.awareness.presence())
        self.room.occupied = False
        self.change(TASK, "on")
        self.assertFalse(self.awareness.presence())
        self.change(MOTION, "unavailable")
        self.assertIsNone(self.awareness.presence())

    def test_event_pulse_only_counts_a_new_press(self):
        self.start(presence=[], pulse=[BUTTON])
        self.change(BUTTON, "2026-03-07T17:00:00Z", event_type="press")
        self.change(BUTTON, "unavailable")
        self.change(BUTTON, "2026-03-07T17:00:01Z", event_type="press")
        self.change(BUTTON, "2026-03-07T17:00:02Z", event_type="press", restored=True)
        self.change(BUTTON, "2026-03-07T17:00:02Z", event_type="press")
        self.assertFalse(self.awareness.presence())
        self.change(BUTTON, "2026-03-08T02:00:00Z", event_type="press")
        self.assertTrue(self.awareness.presence())
        self.clock += 30
        self.awareness.tick()
        self.assertFalse(self.awareness.presence())
        self.change(BUTTON, "unknown")
        self.change(BUTTON, "2026-03-07T18:00:00Z", event_type="press")
        self.assertFalse(self.awareness.presence())
        self.change(BUTTON, "unknown")
        self.change(BUTTON, "2026-03-08T02:00:30Z", event_type="press")
        self.assertTrue(self.awareness.presence())

    def test_bed_or_active_favorite_blocks_light_not_a_stale_favorite(self):
        self.start(sleep=[BED], sleep_source=PLAYER)
        self.assertIsNone(self.awareness.sleeping())
        self.change(PLAYER, "playing", current_favorite_name=" hUSH ")
        self.assertTrue(self.awareness.sleeping())
        self.change(PLAYER, "idle", current_favorite_name="Hush")
        self.assertFalse(self.awareness.sleeping())
        self.change(PLAYER, "playing", current_favorite_name="Music")
        self.assertFalse(self.awareness.sleeping())
        self.change(BED, "on")
        self.change(PLAYER, "unavailable")
        self.assertTrue(self.awareness.sleeping())
        self.change(BED, "off")
        self.change(PLAYER, "playing")
        self.assertIsNone(self.awareness.sleeping())
        self.start(sleep_attribute="sound", sleep_value="Rain")
        self.change(PLAYER, "on", sound="Rain")
        self.assertTrue(self.awareness.sleeping())

    def entry(self):
        return light_plan(self.room.hass, self.room.cfg, (LIGHT,), "enter", self.awareness.sleeping(),
                          self.clock, night=self.awareness.night())

    def test_absent_guest_uses_ordinary_sun_curve_despite_bed_and_sound(self):
        self.start(bedtime="20:00:00", night_end="08:00:00", bedtime_when=STAY, sleep=[BED], sleep_source=PLAYER,
                   bedtime_brightness=10, bedtime_kelvin=2100)
        self.change(LIGHT, "off", **MODES)
        self.change("sun.sun", "below_horizon", elevation=-10)
        self.change(BED, "on")
        self.change(PLAYER, "playing", current_favorite_name="Hush")
        self.assertEqual(self.entry(), ("sleep_or_unknown", None))
        self.change(STAY, "off")
        self.assertFalse(self.awareness.eligible(WAKE))
        self.assertEqual(self.entry()[1].data, {"brightness_pct": 25, "color_temp_kelvin": 2200})
        self.change("sun.sun", "above_horizon", elevation=30)
        self.assertEqual(self.entry()[1].data, {"brightness_pct": 100, "color_temp_kelvin": 4500})
        self.change(STAY, "on")
        self.assertEqual(self.entry(), ("sleep_or_unknown", None))
        self.change(BED, "off")
        self.change(PLAYER, "off")
        self.assertEqual(self.entry()[1].data, {"brightness_pct": 10, "color_temp_kelvin": 2100})

    def test_midnight_rollover_uses_prior_stay_across_reload_and_dst(self):
        self.start(bedtime="20:00:00", night_end="08:00:00", bedtime_when=STAY)
        self.change(STAY, "on")
        self.assertTrue(self.awareness.night())
        self.assertFalse(self.awareness.sleeping())
        self.assertTrue(self.awareness.eligible(WAKE))
        self.at("2026-03-08T05:30:00-05:00")
        self.change(STAY, "off")  # Next stay changed. The previous night still counts.
        self.start()
        self.assertTrue(self.awareness.night())
        self.assertTrue(self.awareness.eligible(WAKE))
        self.assertFalse(self.awareness.eligible(date(2026, 3, 9)))
        self.awareness.awoke(WAKE)
        self.start()
        self.assertFalse(self.awareness.night())
        self.assertTrue(self.awareness.eligible(WAKE))
        self.at("2026-03-08T21:00:00-05:00")
        self.awareness.tick()
        self.at("2026-03-09T06:00:00-05:00")
        self.change(STAY, "on")
        self.assertFalse(self.awareness.eligible(date(2026, 3, 9)))
        self.assertTrue(self.awareness.eligible(date(2026, 3, 10)))
        self.assertFalse(self.awareness.night())

    def test_explicit_morning_gate_and_missing_prior_never_assume_a_stay(self):
        self.at("2026-03-08T05:00:00-05:00")
        self.states[STAY] = State(STAY, "on")
        self.start(bedtime="20:00:00", night_end="08:00:00", bedtime_when=STAY)
        self.assertIsNone(self.awareness.eligible(WAKE))
        self.start(morning_when=PRIOR)
        self.change(PRIOR, "unavailable")
        self.assertIsNone(self.awareness.sleeping())
        self.assertIsNone(self.awareness.eligible(WAKE))
        self.change(PRIOR, "off")
        self.assertFalse(self.awareness.night())
        self.assertFalse(self.awareness.eligible(WAKE))
        self.change(PRIOR, "on")
        self.assertTrue(self.awareness.night())
        self.assertTrue(self.awareness.eligible(WAKE))
        self.at("2026-03-08T08:00:00-05:00")
        self.assertFalse(self.awareness.night())

    def test_both_bed_sides_protect_sleep_after_end_until_each_side_clears(self):
        other = "binary_sensor.second_side"
        self.at("2026-03-08T07:59:00-05:00")
        self.start(bedtime="21:00:00", night_end="08:00:00", bedtime_when=STAY, morning_when=PRIOR,
                   sleep=[BED, other])
        self.change(STAY, "off")
        self.change(PRIOR, "on")
        self.change(BED, "on")
        self.change(other, "on")
        self.change(LIGHT, "off", **MODES)
        self.change("sun.sun", "above_horizon", elevation=30)
        self.assertTrue(self.awareness.sleeping())
        self.at("2026-03-08T08:00:00-05:00")
        self.awareness.tick()
        self.assertFalse(self.awareness.night())
        self.assertEqual(self.entry(), ("sleep_or_unknown", None))
        self.change(BED, "off")
        self.room.saved = json.loads(json.dumps(self.room.saved))
        self.start()
        self.assertTrue(self.awareness.sleeping())
        self.change(other, "unavailable")
        self.assertIsNone(self.awareness.sleeping())
        self.change(other, "on")
        self.assertTrue(self.awareness.sleeping())
        self.change(other, "off")
        self.change(other, "on")
        self.start()
        self.assertFalse(self.awareness.sleeping())
        self.assertEqual(self.entry()[1].data["brightness_pct"], 100)

    def test_sound_confirmed_before_midnight_survives_restart_after_window(self):
        self.start(bedtime="20:00:00", night_end="08:00:00", bedtime_when=STAY, sleep_source=PLAYER)
        self.change(STAY, "on")
        self.change(PLAYER, "playing", current_favorite_name="Hush")
        self.at("2026-03-08T00:00:00-06:00")
        self.change(STAY, "off")
        self.assertTrue(self.awareness.sleeping())
        self.room.saved = json.loads(json.dumps(self.room.saved))
        self.at("2026-03-08T08:01:00-05:00")
        self.start()
        self.assertTrue(self.awareness.sleeping())
        self.change(PLAYER, "playing", current_favorite_name="Music")
        self.assertFalse(self.awareness.sleeping())
        self.change(PLAYER, "playing", current_favorite_name="Hush")
        self.assertFalse(self.awareness.sleeping())

    def test_absent_night_cannot_start_sleep_protection(self):
        self.at("2026-03-08T07:59:00-05:00")
        self.start(bedtime="21:00:00", night_end="08:00:00", bedtime_when=STAY, morning_when=PRIOR,
                   sleep=[BED], sleep_source=PLAYER)
        self.change(STAY, "off")
        self.change(PRIOR, "off")
        self.change(BED, "on")
        self.change(PLAYER, "playing", current_favorite_name="Hush")
        self.assertFalse(self.awareness.sleeping())
        self.at("2026-03-08T08:00:00-05:00")
        self.awareness.tick()
        self.assertFalse(self.awareness.sleeping())

    def test_legacy_room_and_non_wrapping_window(self):
        self.start(sleep=[BED])
        self.assertTrue(self.awareness.eligible(WAKE))
        self.assertFalse(self.awareness.night())
        self.change(BED, "on")
        self.assertTrue(self.awareness.sleeping())
        self.start(bedtime="20:00:00", night_end="22:00:00")
        self.assertTrue(self.awareness.night())
        self.at("2026-03-07T22:00:00-06:00")
        self.assertFalse(self.awareness.night())
