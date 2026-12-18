"""Exercise opt-in zone policies with synthetic temperatures and an injected clock."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from math import inf, nan
import unittest

from custom_components.home_aware.climate_policy import Demand, plan_climate
from custom_components.home_aware.force_policy import force_target, in_window, plan_force
from test_climate_policy import command, thermostat


ZONE = dict(strategy="forced", unit="°F", floor=62, ceiling=80, heat_to=78, cool_to=65)
METRIC = dict(strategy="forced", unit="°C", floor=17, ceiling=27, heat_to=25.5, cool_to=18.5)
PRIORITY = Demand("study", 67, 70, 74, False, False, 66, 71)
OTHER = replace(PRIORITY, area="loft", temperature=77, requesting=False)


def owned(action, since=0, **changes):
    return dict(mode=action, action=action, since=since, **changes)


class TestWindow(unittest.TestCase):
    def test_schedule_uses_local_time_and_excludes_end(self):
        night = dict(window="scheduled", start="21:00:00", end="08:00:00")
        day = dict(window="scheduled", start="08:00:00", end="21:00:00")
        for hour, minute, second, active in ((20, 59, 59, False), (21, 0, 0, True), (0, 0, 0, True),
                                              (7, 59, 59, True), (8, 0, 0, False)):
            local = datetime(2026, 1, 1, hour, minute, second, tzinfo=timezone(timedelta(hours=-5)))
            with self.subTest(local=local):
                self.assertEqual(in_window(night, local), active)
                self.assertEqual(in_window(day, local), not active)
                self.assertTrue(in_window({"window": "all_day"}, local))


class TestGentleZone(unittest.TestCase):
    def test_priority_can_request_without_motion_but_all_members_guard(self):
        for temp, expected in ((77, 73), (79, 71)):
            member = replace(OTHER, temperature=temp, occupied=True)
            self.assertEqual(plan_climate(thermostat(), [PRIORITY, member], 70, "°F", limits=(62, 80)),
                             ("heat", command(expected)))
        missing = replace(OTHER, temperature=None)
        self.assertEqual(plan_climate(thermostat(), [PRIORITY, missing], 70, "°F", limits=(62, 80)),
                         ("invalid_room_temperature", None))
        # Without an explicit zone the same two vacant rooms remain excluded.
        self.assertEqual(plan_climate(thermostat(), [PRIORITY, missing], 70, "°F"), ("steady", None))

    def test_vacant_limit_beats_opposite_priority_without_switching_modes(self):
        for mode, opposite, priority, limit, target in (("heat", "cool", 77, 60, 72),
                                                         ("cool", "heat", 67, 82, 68)):
            rooms = [replace(PRIORITY, temperature=priority), replace(OTHER, temperature=limit)]
            with self.subTest(mode=mode):
                self.assertEqual(plan_climate(thermostat(mode), rooms, 70, "°F", limits=(62, 80)),
                                 (mode, command(target)))
                self.assertEqual(plan_climate(thermostat(opposite), rooms, 70, "°F", limits=(62, 80)),
                                 ("mode_mismatch", None))

    def test_manual_baseline_and_zone_envelope_both_constrain_native_tick(self):
        state = thermostat(min_temp=50.5, current_temperature=78, temperature=76.5)
        rooms = [replace(PRIORITY, temperature=64)]
        self.assertEqual(plan_climate(state, rooms, 76.5, "°F", limits=(62, 78)), ("heat", command(77.5)))
        self.assertEqual(plan_climate(state, rooms, 76.5, "°F", limits=(62, 72)),
                         ("outside_zone_limits", None))
        rooms = [replace(OTHER, temperature=79)]
        self.assertEqual(plan_climate(thermostat(temperature=68), rooms, 72, "°F", limits=(62, 80)),
                         ("conflicting_demand", None))
        for limits in ((62, 62), (80, 62), (49, 80), (62, inf)):
            self.assertEqual(plan_climate(thermostat(), rooms, 70, "°F", limits=limits),
                             ("invalid_limits", None))


class TestForcedZone(unittest.TestCase):
    def test_priority_starts_after_continuous_demand_and_stops_across_far_edge(self):
        for mode, start, edge, beyond in (("heat", 69.9, 74, 74.1), ("cool", 74.1, 70, 69.9)):
            with self.subTest(mode=mode):
                memory = {"mode": "off", "starts": [0]}
                rooms = [replace(PRIORITY, temperature=start), OTHER]
                self.assertEqual(plan_force(ZONE, rooms, memory, 1), ("confirming", None))
                self.assertEqual(memory["want"], mode)
                self.assertEqual(plan_force(ZONE, rooms, memory, 180), ("confirming", None))
                self.assertEqual(plan_force(ZONE, rooms, memory, 181), (mode, mode))
                self.assertNotIn("action", memory)
                self.assertEqual(memory["starts"], [0])
                memory.update(owned(mode, 181))
                rooms[0] = replace(PRIORITY, temperature=edge)
                self.assertEqual(plan_force(ZONE, rooms, memory, 182), ("running", None))
                rooms[0] = replace(PRIORITY, temperature=beyond)
                self.assertEqual(plan_force(ZONE, rooms, memory, 183), ("satisfied", "off"))
                self.assertEqual(memory["action"], mode)

    def test_sleep_band_and_changed_or_interrupted_demand_restart_confirmation(self):
        memory = {"mode": "off"}
        hot = replace(PRIORITY, temperature=76)
        self.assertEqual(plan_force(ZONE, [PRIORITY], memory, 0), ("confirming", None))
        self.assertEqual(plan_force(ZONE, [replace(PRIORITY, sleeping=True)], memory, 179), ("in_band", None))
        self.assertEqual(plan_force(ZONE, [PRIORITY], memory, 180), ("confirming", None))
        self.assertEqual(plan_force(ZONE, [hot], memory, 359), ("confirming", None))
        self.assertEqual(plan_force(ZONE, [hot], memory, 360), ("confirming", None))
        self.assertEqual(plan_force(ZONE, [hot, replace(OTHER, temperature=None)], memory, 538),
                         ("invalid_room_temperature", None))
        self.assertEqual(plan_force(ZONE, [hot], memory, 539), ("confirming", None))
        self.assertEqual(plan_force(ZONE, [hot], memory, 719), ("cool", "cool"))

    def test_all_room_limits_outrank_priority_and_recover_with_hysteresis(self):
        for cfg, mode, priority, start, near, clear, unmet, met in (
            (ZONE, "heat", 77, 62, 62.9, 63, 69.9, 70), (ZONE, "cool", 67, 80, 79.1, 79, 74.1, 74),
            (METRIC, "heat", 25, 17, 17.4, 17.5, 19.9, 20), (METRIC, "cool", 19, 27, 26.6, 26.5, 23.1, 23),
        ):
            with self.subTest(unit=cfg["unit"], mode=mode):
                room = PRIORITY if cfg is ZONE else replace(PRIORITY, low=20, high=23)
                rooms = [replace(room, temperature=priority), replace(OTHER, temperature=start)]
                memory = {"mode": "off"}
                self.assertEqual(plan_force(cfg, rooms, memory, 0), ("confirming", None))
                self.assertEqual(plan_force(cfg, rooms, memory, 180), (mode, mode))
                memory.update(owned(mode, 180))
                rooms[1] = replace(OTHER, temperature=near)
                self.assertEqual(plan_force(cfg, rooms, memory, 181), ("running", None))
                rooms[1] = replace(OTHER, temperature=clear)
                rooms[0] = replace(room, temperature=unmet)
                self.assertEqual(plan_force(cfg, rooms, memory, 182), ("running", None))
                rooms[0] = replace(room, temperature=met)
                self.assertEqual(plan_force(cfg, rooms, memory, 183), ("satisfied", "off"))

    def test_safety_stops_ignore_debounce_rest_caps_and_missing_readings(self):
        for mode, limit, reason in (("heat", 80, "ceiling"), ("cool", 62, "floor")):
            rooms = [PRIORITY, replace(OTHER, temperature=limit), replace(OTHER, area="den", temperature=None)]
            memory = owned(mode, 100, starts=list(range(24)), last_end=99)
            self.assertEqual(plan_force(ZONE, rooms, memory, 101), (reason, "off"))
        rooms = [replace(PRIORITY, temperature=62), replace(OTHER, temperature=80)]
        for action, intent in ((None, None), ("off", None), ("heat", "off"), ("cool", "off")):
            memory = owned(action) if action else {"mode": "heat"}
            self.assertEqual(plan_force(ZONE, rooms, memory, 180), ("conflicting_limits", intent))
            self.assertEqual(plan_climate(thermostat(), rooms, 70, "°F", limits=(62, 80)),
                             ("conflicting_limits", None))

    def test_missing_input_blocks_an_owned_run_but_cannot_extend_it(self):
        memory = owned("heat", 10)
        rooms = [PRIORITY, replace(OTHER, temperature=None)]
        self.assertEqual(plan_force(ZONE, rooms, memory, 11), ("invalid_room_temperature", None))
        self.assertEqual(plan_force(ZONE, rooms, memory, 7210), ("max_run", "off"))

    def test_last_end_survives_relinquishing_ownership(self):
        memory = {"mode": "off", "last_end": 100}
        self.assertEqual(plan_force(ZONE, [PRIORITY], memory, 101), ("confirming", None))
        self.assertEqual(plan_force(ZONE, [PRIORITY], memory, 699), ("resting", None))
        self.assertEqual(plan_force(ZONE, [PRIORITY], memory, 700), ("heat", "heat"))

    def test_reversing_after_coasting_requires_margin_or_a_hard_limit(self):
        for cfg, last, edge, near, far, crossed, want in (
            (ZONE, "heat", 74, 74.9, 75, 80, "cool"),
            (ZONE, "cool", 70, 69.1, 69, 62, "heat"),
            (METRIC, "heat", 23, 23.4, 23.5, 27, "cool"),
            (METRIC, "cool", 20, 19.6, 19.5, 17, "heat"),
        ):
            room = PRIORITY if cfg is ZONE else replace(PRIORITY, low=20, high=23)
            memory = owned("off", 0, last_direction=last)
            self.assertEqual(plan_force(cfg, [replace(room, temperature=edge)], memory, 1), ("in_band", None))
            for instant in (100, 1200):
                self.assertEqual(plan_force(cfg, [replace(room, temperature=near)], memory, instant),
                                 ("coasting", None))
            self.assertEqual(plan_force(cfg, [replace(room, temperature=far)], memory, 1201), ("confirming", None))
            self.assertEqual(plan_force(cfg, [replace(room, temperature=far)], memory, 1381), (want, want))
            rooms = [replace(room, temperature=near), replace(OTHER, temperature=crossed)]
            self.assertEqual(plan_force(cfg, rooms, memory, 1382), (want, want))

    def test_reversal_stops_before_rest_and_never_skips_rest(self):
        memory = {"mode": "cool"}
        self.assertEqual(plan_force(ZONE, [PRIORITY], memory, 0), ("confirming", None))
        self.assertEqual(plan_force(ZONE, [PRIORITY], memory, 180), ("reversal", "off"))
        memory.update(owned("off", 181, last_end=181))
        self.assertEqual(plan_force(ZONE, [PRIORITY], memory, 780), ("resting", None))
        self.assertEqual(plan_force(ZONE, [PRIORITY], memory, 781), ("heat", "heat"))
        memory.update(owned("heat", 781))
        self.assertEqual(plan_force(ZONE, [PRIORITY], memory, 7980), ("running", None))
        self.assertEqual(plan_force(ZONE, [PRIORITY], memory, 7981), ("max_run", "off"))

    def test_start_cap_counts_rolling_day_without_mutating_history(self):
        for owned_off in (True, False):
            starts = [1000 + i * 1000 for i in range(24)]
            memory = owned("off", 25000) if owned_off else {"mode": "off"}
            memory["starts"] = starts.copy()
            self.assertEqual(plan_force(ZONE, [PRIORITY], memory, 87000), ("confirming", None))
            self.assertEqual(plan_force(ZONE, [PRIORITY], memory, 87399),
                             ("start_cap", "release" if owned_off else None))
            self.assertEqual(plan_force(ZONE, [PRIORITY], memory, 87400), ("heat", "heat"))
            self.assertEqual(memory["starts"], starts)

    def test_invalid_inputs_do_not_arm_a_start(self):
        for cfg, rooms, mode, reason in (
            (dict(ZONE, strategy="gentle"), [PRIORITY], "off", "not_forced"),
            (ZONE, [PRIORITY], "heat_cool", "unrestorable_mode"),
            (ZONE, [], "off", "invalid_room_temperature"),
            (ZONE, [PRIORITY, replace(OTHER, temperature=nan)], "off", "invalid_room_temperature"),
            (ZONE, [replace(PRIORITY, sleeping=None)], "off", "unknown_sleep"),
            (ZONE, [replace(PRIORITY, low=None)], "off", "invalid_comfort_band"),
            (dict(ZONE, floor=80), [PRIORITY], "off", "invalid_limits"),
            (dict(ZONE, heat_to=74), [PRIORITY], "off", "invalid_force_targets"),
            (dict(ZONE, cool_to=70), [PRIORITY], "off", "invalid_force_targets"),
        ):
            with self.subTest(reason=reason, cfg=cfg):
                memory = {"mode": mode, "want": "heat", "want_since": 0}
                self.assertEqual(plan_force(cfg, rooms, memory, 180), (reason, None))
                self.assertNotIn("want", memory)

    def test_forced_grid_rounds_inward_across_units_and_hardware_limits(self):
        for cfg, grid, step, heat, cool in (
            (ZONE, ("°F", 60, 90), 1, 78, 65), (ZONE, ("°F", 60.5, 77.9), 1, 77.5, 65.5),
            (ZONE, ("°C", 10, 32), 0.5, 77.9, 65.3), (METRIC, ("°F", 50, 90), 1, 25, 34 / 1.8),
            (METRIC, ("°C", 19, 25), 0.5, 25, 19),
        ):
            with self.subTest(cfg=cfg, grid=grid):
                self.assertAlmostEqual(force_target(cfg, "heat", grid, step), heat)
                self.assertAlmostEqual(force_target(cfg, "cool", grid, step), cool)
        for grid, step in ((("°F", 81, 90), 1), (("K", 10, 30), 1), (("°F", 60, 90), 0),
                           (("°F", nan, 90), 1), (("°F", 60, 90), None)):
            for mode in ("heat", "cool"):
                self.assertIsNone(force_target(ZONE, mode, grid, step))
