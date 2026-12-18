"""Exercise shared setpoint decisions using synthetic Home Assistant states."""

from dataclasses import replace
from math import inf, nan
import unittest

from homeassistant.components.climate.const import ClimateEntityFeature
from homeassistant.core import State

from custom_components.home_aware.climate_policy import Demand, plan_climate
from custom_components.home_aware.common import Action


COLD = Demand("study", 66, 68, 75, True, False, 65, 71)
HOT = replace(COLD, area="loft", temperature=78)


def thermostat(mode="heat", **attributes):
    return State("climate.hall", mode, {
        "supported_features": ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE,
        "temperature": 70, "current_temperature": 70, "min_temp": 45, "max_temp": 95,
        "target_temp_step": 0.5 if attributes.get("temperature_unit") == "°C" else 1,
        **attributes,
    })


def command(target):
    return Action("climate.set_temperature", ("climate.hall",), {"temperature": target})


class TestClimatePolicy(unittest.TestCase):
    def test_one_offset_for_shared_thermostat_in_either_room_order(self):
        rooms = [COLD, replace(COLD, area="den", temperature=67), replace(HOT, occupied=False)]
        for order in (rooms, rooms[::-1]):
            # The study needs two degrees. The thermostat reads 69, not its 70 target.
            self.assertEqual(plan_climate(thermostat(current_temperature=69), order, 70, "°F"),
                             ("heat", command(71)))

    def test_other_rooms_limit_how_far_the_setpoint_can_move(self):
        warm = replace(HOT, temperature=74)
        cool = replace(COLD, temperature=69)
        self.assertEqual(plan_climate(thermostat(), [COLD, warm], 70, "°F"), ("heat", command(71)))
        self.assertEqual(plan_climate(thermostat("cool"), [HOT, cool], 70, "°F"), ("cool", command(69)))

    def test_sleep_band_applies_even_without_motion(self):
        sleeping = replace(HOT, temperature=73, occupied=False, sleeping=True)
        self.assertEqual(plan_climate(thermostat("cool"), [sleeping], 70, "°F"), ("cool", command(68)))
        self.assertEqual(plan_climate(thermostat(), [replace(COLD, sleeping=True)], 70, "°F"),
                         ("steady", None))

    def test_vacant_or_comfortable_rooms_restore_the_manual_baseline(self):
        for rooms in ([], [replace(COLD, occupied=False)], [replace(COLD, temperature=68)]):
            with self.subTest(rooms=rooms):
                self.assertEqual(plan_climate(thermostat(temperature=73), rooms, 70, "°F"),
                                 ("baseline", command(70)))

    def test_conflict_abstains_instead_of_resetting_or_voting(self):
        for mode in ("heat", "cool"):
            for rooms in ([COLD, HOT], [HOT, COLD], [COLD, replace(HOT, temperature=75)],
                          [HOT, replace(COLD, temperature=68)]):
                with self.subTest(mode=mode, rooms=rooms):
                    self.assertEqual(plan_climate(thermostat(mode, temperature=72), rooms, 70, "°F"),
                                     ("conflicting_demand", None))

    def test_incompatible_demand_cannot_switch_modes_or_reset_target(self):
        for mode, room in (("heat", HOT), ("cool", COLD)):
            self.assertEqual(plan_climate(thermostat(mode, temperature=72), [room], 70, "°F"),
                             ("mode_mismatch", None))

    def test_no_compounding_until_the_manual_base_changes(self):
        rooms = [replace(COLD, temperature=60)]
        self.assertEqual(plan_climate(thermostat(temperature=72), rooms, 70, "°F"), ("heat", command(73)))
        adjusted = thermostat(temperature=73, current_temperature=73)
        self.assertEqual(plan_climate(adjusted, rooms, 70, "°F"), ("steady", None))
        self.assertEqual(plan_climate(adjusted, rooms, 73, "°F"), ("heat", command(76)))

    def test_celsius_delta_rounds_inward_at_both_limits(self):
        for mode, measured, expected, fine in (("heat", 16, 23.5, 23.6), ("cool", 27, 20.5, 20.4)):
            room = Demand("study", measured, 20, 23, True, False, 18, 22)
            attrs = dict(temperature_unit="°C", current_temperature=22, temperature=22, min_temp=7, max_temp=35)
            with self.subTest(mode=mode):
                self.assertEqual(plan_climate(thermostat(mode, **attrs), [room], 22, "°C"),
                                 (mode, command(expected)))
                self.assertEqual(plan_climate(thermostat(mode, **attrs, target_temp_step=0.1), [room], 22, "°C"),
                                 (mode, command(fine)))

    def test_quantization_honors_device_grid_and_limits(self):
        state = thermostat(min_temp=50.5, max_temp=72.3, temperature=69.5)
        self.assertEqual(plan_climate(state, [COLD], 69.5, "°F"), ("heat", command(71.5)))
        coarse = thermostat(min_temp=50, max_temp=73.1, target_temp_step=4)
        self.assertEqual(plan_climate(coarse, [COLD], 71, "°F"), ("no_safe_target", None))

    def test_extreme_baseline_requires_a_safe_reachable_tick(self):
        state = thermostat(temperature=91, target_temp_step=0.5)
        self.assertEqual(plan_climate(state, [], 91, "°F"), ("baseline", command(89.5)))
        self.assertEqual(plan_climate(state, [], 95, "°F"), ("no_safe_target", None))
        state = thermostat("cool", temperature=51, current_temperature=54)
        hot = replace(HOT, temperature=60, low=51, high=54)
        self.assertEqual(plan_climate(state, [hot], 51, "°F"), ("cool", command(50)))

    def test_bad_room_cannot_be_silently_dropped_from_a_shared_plan(self):
        for change, reason in (
            ({"occupied": None}, "unknown_presence"), ({"sleeping": None}, "unknown_presence"),
            ({"temperature": None}, "invalid_room_temperature"), ({"temperature": inf}, "invalid_room_temperature"),
            ({"temperature": 31}, "invalid_room_temperature"), ({"low": None}, "invalid_comfort_band"),
            ({"high": nan}, "invalid_comfort_band"), ({"high": 68.4}, "invalid_comfort_band"),
            ({"high": 67}, "invalid_comfort_band"), ({"low": 49}, "invalid_comfort_band"),
            ({"high": 90}, "invalid_comfort_band"), ({"sleeping": True, "sleep_high": inf}, "invalid_comfort_band"),
        ):
            with self.subTest(change=change):
                other = replace(COLD, area="den", **change)
                self.assertEqual(plan_climate(thermostat(), [COLD, other], 70, "°F"), (reason, None))
        self.assertEqual(plan_climate(thermostat(), [replace(COLD, high=68.5)], 70, "°F"), ("heat", command(72)))

    def test_only_single_setpoint_climate_in_heat_or_cool(self):
        for mode in ("off", "fan_only", "auto", "dry", "heat_cool", "unknown", "unavailable"):
            with self.subTest(mode=mode):
                self.assertIsNone(plan_climate(thermostat(mode), [COLD], 70, "°F")[1])
        for flags in (None, 0, 2, -1, 1.5, True, "1"):
            with self.subTest(flags=flags):
                self.assertEqual(plan_climate(thermostat(supported_features=flags), [COLD], 70, "°F"),
                                 ("unsupported_target", None))
        dual = thermostat(supported_features=3, target_temp_low=68, target_temp_high=75)
        self.assertEqual(plan_climate(dual, [COLD], 70, "°F"), ("unsupported_target", None))
        wrong_domain = State("sensor.hall", "heat", thermostat().attributes)
        self.assertEqual(plan_climate(wrong_domain, [COLD], 70, "°F"), ("thermostat_unavailable", None))

    def test_unsupported_units_and_invalid_thermostat_values_abstain(self):
        for unit in ("°C", "K"):
            self.assertEqual(plan_climate(thermostat(temperature_unit="°F"), [COLD], 70, unit),
                             ("unit_mismatch", None))
        for base in (None, nan, -inf, True, 10**400):
            with self.subTest(base=base):
                self.assertEqual(plan_climate(thermostat(), [COLD], base, "°F"), ("invalid_thermostat", None))
        for field, bad in (("temperature", inf), ("temperature", 96), ("current_temperature", None),
                           ("current_temperature", 105), ("min_temp", nan), ("max_temp", 44),
                           ("target_temp_step", 0), ("target_temp_step", -1), ("target_temp_step", inf),
                           ("target_temp_step", None), ("target_temp_step", "bad"), ("target_temp_step", True)):
            with self.subTest(field=field, bad=bad):
                self.assertEqual(plan_climate(thermostat(**{field: bad}), [COLD], 70, "°F"),
                                 ("invalid_thermostat", None))
