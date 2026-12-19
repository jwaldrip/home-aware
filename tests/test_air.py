"""Air proposals against synthetic states and Core's own service handlers."""

import unittest

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.components.fan.const import DATA_COMPONENT as FANS
from homeassistant.components.humidifier import HumidifierDeviceClass, HumidifierEntity
from homeassistant.components.humidifier.const import DATA_COMPONENT as HUMIDIFIERS
from homeassistant.core import State
from homeassistant.setup import async_setup_component

from custom_components.home_aware.air import (
    advisories, cap_purifier, exception_active, plan_fan, plan_humidity, plan_purifier,
    purifier_level, stop_purifier, ventilation,
)
from custom_components.home_aware.common import Action
from harness import CoreCase

POWER = FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF
VARIABLE = POWER | FanEntityFeature.SET_SPEED


def fan(power="off", features=VARIABLE, **attrs):
    return State("fan.ceiling", power, {"supported_features": features, **attrs})


def regulator(kind="humidifier", power="on", **attrs):
    return State("humidifier.room", power, {
        "device_class": kind, "humidity": 50, "min_humidity": 20, "max_humidity": 80, **attrs,
    })


class TestFan(unittest.TestCase):
    def test_three_speeds_in_both_temperature_units(self):
        for unit, high, temps in (("°C", 25, (25, 26, 27)), ("°F", 77, (77, 78.8, 80.6))):
            for temp, pct in zip(temps, (33, 66, 100), strict=True):
                with self.subTest(unit=unit, temp=temp):
                    _, proposal = plan_fan(fan(percentage=100), temp, high, True, False, unit)
                    self.assertEqual(proposal, Action("fan.turn_on", ("fan.ceiling",), {"percentage": pct}))

    def test_speed_readback_hysteresis_and_sleep(self):
        self.assertEqual(plan_fan(fan(), 28, 25, True, True, "°C"),
                         ("sleep_cap", Action("fan.turn_on", ("fan.ceiling",), {"percentage": 33})))
        running = fan("on", percentage=67, preset_mode="Medium", percentage_step=100 / 3)
        self.assertIsNone(plan_fan(running, 25.8, 25, True, False, "°C")[1])
        self.assertIsNone(plan_fan(running, 26.3, 25, True, False, "°C")[1])
        low = Action("fan.set_percentage", ("fan.ceiling",), {"percentage": 33})
        self.assertEqual(plan_fan(running, 25.4, 25, True, False, "°C")[1], low)
        self.assertEqual(plan_fan(running, 30, 25, True, True, "°C")[1], low)
        self.assertIsNone(plan_fan(fan("on", percentage=20), 30, 25, True, True, "°C")[1])
        self.assertIsNone(plan_fan(fan("on", preset_mode="low"), 24.8, 25, True, False, "°C")[1])
        self.assertIsNone(plan_fan(fan(), 24.8, 25, True, False, "°C")[1])
        self.assertEqual(plan_fan(running, 76.1, 77, True, False, "°F")[1],
                         Action("fan.turn_off", ("fan.ceiling",), {}))

    def test_vacancy_uses_power_even_without_a_temperature_or_speed(self):
        self.assertEqual(plan_fan(fan("on"), None, None, False, None, "°C"),
                         ("vacant", Action("fan.turn_off", ("fan.ceiling",), {})))
        self.assertIsNone(plan_fan(fan(), 30, 25, False, False, "°C")[1])
        self.assertIsNone(plan_fan(fan("on", FanEntityFeature.SET_SPEED), 30, 25, False, False, "°C")[1])

    def test_binary_power_and_discrete_steps(self):
        self.assertEqual(plan_fan(fan(features=POWER), 28, 25, True, False, "°C")[1],
                         Action("fan.turn_on", ("fan.ceiling",), {}))
        self.assertIsNone(plan_fan(fan(features=POWER), 28, 25, True, True, "°C")[1])
        self.assertIsNone(plan_fan(fan("on", POWER), 28, 25, True, False, "°C")[1])
        self.assertEqual(plan_fan(fan(percentage_step=25), 25, 25, True, False, "°C")[1].data,
                         {"percentage": 25})
        self.assertIsNone(plan_fan(fan("on", percentage_step=25, percentage=25), 25, 25, True, False, "°C")[1])

    def test_invalid_or_missing_signal_never_starts_a_fan(self):
        for inputs in ((None, 25, True, False, "°C"), (30, None, True, False, "°C"),
                       (30, 25, None, False, "°C"), (30, 25, True, None, "°C"),
                       (30, 25, True, False, "K"), (float("nan"), 25, True, False, "°C")):
            with self.subTest(inputs=inputs):
                self.assertIsNone(plan_fan(fan(), *inputs)[1])

    def test_presets_missing_features_and_unobservable_speed(self):
        for state in (None, fan("unknown"), fan("unavailable"), fan(features=0),
                      fan(features=FanEntityFeature.TURN_ON), fan(features=FanEntityFeature.SET_SPEED),
                      fan("on", percentage=None), fan("on", percentage=100, preset_mode="breeze"),
                      fan(percentage_step=0), State("switch.fan", "off", {"supported_features": VARIABLE})):
            with self.subTest(state=state):
                self.assertIsNone(plan_fan(state, 29, 25, True, False, "°C")[1])
                self.assertIsNone(plan_purifier(state, 25, 10, False)[1])
        auto = fan("on", percentage=100, preset_mode="auto")
        self.assertIsNone(plan_fan(auto, 18, 25, False, False, "°C")[1])
        self.assertIsNone(plan_purifier(auto, 1, 10, False)[1])


class TestAirQuality(unittest.TestCase):
    def test_pm25_speed_and_clear_thresholds_track_target(self):
        for reading, pct in ((10, 33), (15, 66), (20, 100)):
            self.assertEqual(plan_purifier(fan(), reading, 10, False)[1].data, {"percentage": pct})
        self.assertEqual(plan_purifier(fan(), 20, 20, False)[1].data, {"percentage": 33})
        self.assertIsNone(plan_purifier(fan(), 9, 10, False)[1])
        self.assertIsNone(plan_purifier(fan("on", percentage=33), 9, 10, False)[1])
        self.assertEqual(plan_purifier(fan("on", POWER), 8, 10, False),
                         ("pm25_clear", Action("fan.turn_off", ("fan.ceiling",), {})))
        self.assertEqual(plan_purifier(fan(), 80, 10, True)[1].data, {"percentage": 33})
        self.assertIsNone(plan_purifier(fan(features=POWER), 80, 10, True)[1])
        self.assertIsNone(plan_purifier(fan(), 80, 10, None)[1])
        for reading in (None, -1, float("inf")):
            self.assertIsNone(plan_purifier(fan("on", POWER), reading, 10, False)[1])
        self.assertIsNone(plan_purifier(fan(), 80, 0, False)[1])

    def test_preclean_floor_and_cooking_priority(self):
        for reading in (None, 0, 8, 10, 15):
            self.assertEqual(plan_purifier(fan(), reading, 10, False, preclean=True),
                             ("preclean", Action("fan.turn_on", ("fan.ceiling",), {"percentage": 66})))
        self.assertEqual(plan_purifier(fan(), 20, 10, False, preclean=True),
                         ("pm25_high", Action("fan.turn_on", ("fan.ceiling",), {"percentage": 100})))
        high = fan("on", percentage=100)
        self.assertIsNone(plan_purifier(high, 19, 10, False, preclean=True)[1])
        self.assertEqual(plan_purifier(high, 18, 10, False, preclean=True)[1].data, {"percentage": 66})
        self.assertEqual(plan_purifier(fan(), 10, 40, False, cooking=True, preclean=True),
                         ("cooking", Action("fan.turn_on", ("fan.ceiling",), {"percentage": 100})))
        self.assertIsNone(plan_purifier(fan(), None, 10, False, cooking=True)[1])
        for state in (fan(), fan("on", percentage=33)):
            for reading in (None, 50):
                self.assertIsNone(plan_purifier(state, reading, 10, None, cooking=True,
                                                preclean=True, exception=30)[1])
        self.assertEqual(plan_purifier(fan(), 50, 10, True, cooking=True, preclean=True)[1].data,
                         {"percentage": 33})

    def test_exception_holds_only_above_cap(self):
        high = fan("on", percentage=100)
        low = fan("on", percentage=33)
        for state, reading, expected in ((fan(), 30, True), (fan(), 29, False), (low, 29, False),
                                         (high, 29, True), (high, 28, False), (high, None, False)):
            self.assertEqual(exception_active(state, reading, 10, 30, "low"), expected)
        for disabled in (0, 9, 10):
            self.assertFalse(exception_active(high, 80, 10, disabled, "low"))
        self.assertEqual(plan_purifier(low, 30, 10, True, exception=30),
                         ("pm25_exception", Action("fan.set_percentage", ("fan.ceiling",), {"percentage": 100})))
        self.assertIsNone(plan_purifier(high, 29, 10, True, exception=30)[1])
        self.assertEqual(plan_purifier(high, 28, 10, True, exception=30)[1].data, {"percentage": 33})
        self.assertEqual(plan_purifier(fan(features=POWER), 30, 10, True, sleep_speed="off", exception=30),
                         ("pm25_exception", Action("fan.turn_on", ("fan.ceiling",), {})))
        self.assertEqual(plan_purifier(high, 20, 10, True, sleep_speed="off", cooking=True),
                         ("sleep_off", Action("fan.turn_off", ("fan.ceiling",), {})))

    def test_sleep_grid_and_cap_without_reading(self):
        for step, low, medium in ((25, 25, 75), (50, 50, 50), (100 / 3, 33, 66)):
            unit = fan(percentage_step=step)
            for reading, pct in ((10, low), (30, medium)):
                self.assertEqual(plan_purifier(unit, reading, 10, True, sleep_speed="medium")[1].data,
                                 {"percentage": pct})
            running = fan("on", percentage_step=step, percentage=100)
            self.assertEqual(cap_purifier(running, "medium")[1].data, {"percentage": medium})
            self.assertIsNone(cap_purifier(fan("on", percentage_step=step, percentage=low), "medium")[1])
        for unit in (fan("on", POWER), fan("on", percentage_step=100, percentage=100)):
            self.assertIsNone(plan_purifier(unit, 30, 10, True)[1])
            self.assertEqual(cap_purifier(unit, "low"), ("sleep_cap", Action("fan.turn_off", ("fan.ceiling",), {})))
            self.assertEqual(purifier_level(unit), 3)
        self.assertIsNone(cap_purifier(fan(), "medium")[1])
        self.assertIsNone(plan_purifier(fan(percentage_step=100), 30, 10, True, sleep_speed="medium")[1])
        auto = fan("on", preset_mode="auto", percentage=100)
        self.assertIsNone(stop_purifier(auto, "ended")[1])
        self.assertIsNone(cap_purifier(auto, "off")[1])
        self.assertIsNone(purifier_level(auto))
        self.assertIsNone(purifier_level(fan("on")))
        self.assertEqual(purifier_level(fan("on", preset_mode="medium", percentage_step=25)), 2)
        self.assertEqual(purifier_level(fan("on", percentage=50, percentage_step=50)), 1)

    def test_outdoor_advice_keeps_indoor_reasons(self):
        alerts = ["co2_high", "voc_high"]
        self.assertEqual(ventilation(alerts, False, 35, True, 35),
                         ("keep_closed", [*alerts, "outdoor_smoke"], "smoke"))
        self.assertEqual(ventilation(alerts, False, None, True, 35),
                         (None, [*alerts, "outdoor_unknown"], "unknown"))
        self.assertEqual(ventilation(alerts, False, 34, True, 35), ("ventilate", alerts, "clear"))
        self.assertEqual(ventilation([], False, 34, True, 35), (None, [], "clear"))
        self.assertEqual(ventilation([], True, None, False, 35), ("within_limits", [], None))

    def test_ventilation_is_advisory_only_and_independent(self):
        self.assertEqual(advisories(1000, 501, 1000, 500), ["co2_high", "voc_high"])
        self.assertEqual(advisories(1200, None, 1000, 500), ["co2_high"])
        self.assertEqual(advisories(None, 550, 1000, 500), ["voc_high"])
        self.assertEqual(advisories(999, 499, 1000, 500), [])
        self.assertEqual(advisories(float("inf"), 700, 1000, float("nan")), [])

    def test_humidity_targets_use_device_grid_inside_room_band(self):
        for kind, reading, expected in (("humidifier", 25, 42), ("dehumidifier", 75, 52)):
            state = regulator(kind, min_humidity=32, target_humidity_step=5)
            self.assertEqual(plan_humidity(state, reading, 39, 55)[1],
                             Action("humidifier.set_humidity", ("humidifier.room",), {"humidity": expected}))
            self.assertIsNone(plan_humidity(regulator(kind, humidity=expected, min_humidity=32,
                                                       target_humidity_step=5), reading, 39, 55)[1])
        self.assertEqual(plan_humidity(regulator(min_humidity=45), 25, 40, 55)[1].data, {"humidity": 45})
        self.assertIsNone(plan_humidity(regulator(), 45, 40, 55)[1])
        self.assertIsNone(plan_humidity(regulator("dehumidifier"), 25, 40, 55)[1])

    def test_humidity_never_starts_device_or_guesses_target_support(self):
        for state in (None, regulator(power="off"), regulator(power="unavailable"), regulator("dehumidifier", "off"),
                      regulator(None), regulator("fan"), regulator(humidity=None, supported_features=1),
                      regulator(min_humidity=None), regulator(max_humidity=35, humidity=30),
                      regulator(target_humidity_step=0), regulator(mode="sleep")):
            with self.subTest(state=state):
                self.assertIsNone(plan_humidity(state, 22, 40, 55)[1])
        for reading, low, high in ((None, 40, 55), (-1, 40, 55), (20, 55, 40), (20, 25, 70)):
            self.assertIsNone(plan_humidity(regulator(), reading, low, high)[1])


class _CeilingFan(FanEntity):
    _attr_name = "Ceiling"
    _attr_should_poll = False
    _attr_speed_count = 3
    _attr_supported_features = VARIABLE

    async def async_turn_on(self, percentage=None, preset_mode=None, **kwargs):
        self._attr_percentage = percentage
        self.async_write_ha_state()

    async def async_set_percentage(self, percentage):
        self._attr_percentage = percentage
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs):
        self._attr_percentage = 0
        self.async_write_ha_state()


class _Regulator(HumidifierEntity):
    _attr_name = "Room"
    _attr_should_poll = False
    _attr_device_class = HumidifierDeviceClass.HUMIDIFIER
    _attr_is_on = True
    _attr_target_humidity = 30
    _attr_target_humidity_step = 5

    async def async_set_humidity(self, humidity):
        self._attr_target_humidity = humidity
        self.async_write_ha_state()


class TestCoreServices(CoreCase):
    async def apply(self, plan):
        reason, proposal = plan
        self.assertIsNotNone(proposal, reason)
        domain, service = proposal.service.split(".")
        await self.hass.services.async_call(domain, service, {"entity_id": list(proposal.targets), **proposal.data},
                                            blocking=True)
        return self.hass.states.get(proposal.targets[0])

    async def test_purifier_schedule_and_sleep_response(self):
        self.assertTrue(await async_setup_component(self.hass, "fan", {}))
        unit = _CeilingFan()
        await self.hass.data[FANS].async_add_entities([unit])
        state = self.hass.states.get(unit.entity_id)
        self.assertEqual(purifier_level(state), 0)
        state = await self.apply(plan_purifier(state, None, 10, False, preclean=True))
        self.assertEqual(state.attributes["percentage"], 66)
        state = await self.apply(plan_purifier(state, 10, 10, False, cooking=True))
        self.assertEqual(state.attributes["percentage"], 100)
        state = await self.apply(cap_purifier(state, "low"))
        self.assertEqual(state.attributes["percentage"], 33)
        state = await self.apply(plan_purifier(state, 30, 10, True, exception=30))
        self.assertEqual(state.attributes["percentage"], 100)
        state = await self.apply(plan_purifier(state, 28, 10, True, sleep_speed="off", exception=30))
        self.assertEqual(state.state, "off")

    async def test_real_service_schemas_and_observed_response(self):
        for domain in ("fan", "humidifier"):
            self.assertTrue(await async_setup_component(self.hass, domain, {}))
        ceiling, regulator = _CeilingFan(), _Regulator()
        await self.hass.data[FANS].async_add_entities([ceiling])
        await self.hass.data[HUMIDIFIERS].async_add_entities([regulator])
        state = self.hass.states.get(ceiling.entity_id)
        self.assertEqual(state.state, "off")
        state = await self.apply(plan_fan(state, 26, 25, True, False, "°C"))
        self.assertEqual((state.state, state.attributes["percentage"]), ("on", 66))
        self.assertIsNone(plan_fan(state, 26, 25, True, False, "°C")[1])
        state = await self.apply(plan_fan(state, 29, 25, True, True, "°C"))
        self.assertEqual((state.state, state.attributes["percentage"]), ("on", 33))
        state = await self.apply(plan_fan(state, None, None, False, None, "°C"))
        self.assertEqual((state.state, state.attributes["percentage"]), ("off", 0))
        state = await self.apply(plan_purifier(state, 25, 10, False))
        self.assertEqual((state.state, state.attributes["percentage"]), ("on", 100))
        state = await self.apply(plan_purifier(state, 8, 10, False))
        self.assertEqual(state.state, "off")
        state = await self.apply(plan_humidity(self.hass.states.get(regulator.entity_id), 25, 39, 55))
        self.assertEqual((state.state, state.attributes["humidity"]), ("on", 40))
        self.assertIsNone(plan_humidity(state, 25, 39, 55)[1])
