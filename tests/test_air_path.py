"""Room air decisions through Home Assistant's native flow, event bus and services."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from homeassistant.core import Context

from harness import CoreCase
from test_comfort import FAN, PRESENCE

PARTICLES = {"device_class": "pm25", "unit_of_measurement": "μg/m³"}
DOOR = "binary_sensor.study_door"
COOK = "input_boolean.cooking"
PM = "sensor.kitchen_pm"
FILTER = "fan.study_filter"


class AirCase(CoreCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        day = datetime.now(timezone.utc) - timedelta(days=7)
        self.clock = day.replace(hour=23, minute=50, second=0, microsecond=0).timestamp()
        self.enterContext(patch("custom_components.home_aware.room.time", lambda: self.clock))
        self.set(PRESENCE, "on")
        self.set(FILTER, "off", FAN)
        self.set(COOK, "off")
        self.set(DOOR, "on", {"device_class": "door"})
        self.record("fan", ("turn_on", "turn_off", "set_percentage"), self.feedback)

    def feedback(self, call):
        eid = call.data["entity_id"]
        if not isinstance(eid, str):
            eid, = eid
        pct = 0 if call.service == "turn_off" else call.data.get("percentage", 100)
        self.set(eid, "on" if pct else "off", {**FAN, "percentage": pct}, context=call.context)

    async def advance(self, seconds, *rooms):
        self.clock += seconds
        for room in rooms:
            room.tick(None)
        await self.settle()

    async def source(self, reading, **air):
        self.set(PM, str(reading), PARTICLES)
        return await self.add_room("Kitchen", {"presence": [PRESENCE], "air": {"pm25": [PM], **air},
                                   "shared_air": {"airspace": "Downstairs", "cooking": COOK}})

    async def member(self, *, doors=(DOOR,), **air):
        return await self.add_room("Study", {"presence": [PRESENCE], "air": {"purifier": FILTER, **air},
                                   "shared_air": {"airspace": "downstairs", "doors": list(doors)}})

    def speed(self, eid=FILTER):
        return self.hass.states.get(eid).attributes["percentage"]


class TestAirPath(AirCase):
    async def test_shared_monitor_and_door(self):
        await self.source(25)
        study = await self.member()
        shared = self.entity(study, "sensor", "airspace_pm25")
        state = self.hass.states.get(self.entity(study, "sensor", "purifier_decision"))
        self.assertEqual(state.state, "would_turn_on")
        self.assertEqual(state.attributes["source"], "Kitchen")
        self.assertEqual(state.attributes["basis"], "airspace")
        self.assertEqual(float(self.hass.states.get(shared).state), 25)
        self.assertNotIn("pm25", study.metrics)
        self.assertEqual(self.calls, [])
        await self.enable(study, "purifier")
        await self.advance(0, study)
        self.assertEqual([call.service for call in self.calls], ["turn_on"])
        self.assertEqual(self.speed(), 100)
        self.set(DOOR, "off")
        await self.settle()
        self.assertEqual(self.hass.states.get(shared).state, "unknown")
        self.assertEqual(self.hass.states.get(shared).attributes["basis"], "isolated")
        self.assertEqual([call.service for call in self.calls], ["turn_on", "turn_off"])
        self.set(PM, "90", PARTICLES)
        await self.advance(601, study)
        self.assertEqual(self.speed(), 0)
        self.assertEqual(len(self.calls), 2)
        print("air_observe=0 shared=100 closed=off isolated_starts=0")

    async def test_cooking_needs_local_particles_and_cannot_bypass_a_sleep_cap(self):
        kitchen = "fan.kitchen_filter"
        self.set(kitchen, "off", FAN)
        source = await self.source(3, purifier=kitchen)
        study = await self.member(pm_target=20)
        self.set("fan.bedroom", "off", FAN)
        self.set("binary_sensor.bed", "on")
        bed = await self.add_room("Bed", {"presence": [PRESENCE], "sleep": ["binary_sensor.bed"],
                                  "air": {"purifier": "fan.bedroom"}, "shared_air": {"airspace": "Downstairs"}})
        for room in (source, study, bed):
            await self.enable(room, "purifier")
        self.set(COOK, "on")
        await self.settle()
        self.assertFalse(self.calls)
        self.set(PM, "11", PARTICLES)
        await self.settle()
        self.assertEqual((self.speed(kitchen), self.speed(), self.speed("fan.bedroom")), (100, 100, 33))
        self.assertEqual(len(self.calls), 3)
        self.set(COOK, "off")
        self.set(PM, "3", PARTICLES)
        await self.advance(599, study, source, bed)
        self.assertEqual(len(self.calls), 3)
        await self.advance(1, study, source, bed)
        self.assertEqual((self.speed(kitchen), self.speed(), self.speed("fan.bedroom")), (0, 0, 0))

    async def test_connected_maximum_is_distinct_from_local_pm_and_splits_both_ways(self):
        source = await self.source(10)
        other, contact = "sensor.study_pm", "binary_sensor.hall_door"
        self.set(other, "18", PARTICLES)
        self.set(contact, "off", {"device_class": "opening"})
        study = await self.member(pm25=[other], doors=(DOOR, contact))
        self.assertEqual(source.air.pm25, 18)
        self.assertEqual(source.metrics["pm25"], 10)
        self.assertEqual(study.air.source, "Study")
        self.set(DOOR, "unavailable")
        await self.settle()
        self.assertEqual((source.air.pm25, study.air.pm25, study.air.doors), (10, 18, "unknown"))
        self.set(PM, "32", PARTICLES)
        self.set(contact, "on", {"restored": True})
        await self.settle()
        self.assertEqual(study.air.pm25, 18)
        self.set(contact, "on", {"device_class": "opening"})
        await self.settle()
        self.assertEqual(study.air.pm25, 32)
        self.set(PM, "50", {**PARTICLES, "restored": True})
        await self.settle()
        self.assertEqual(study.air.pm25, 18)
        self.set(PM, "50", {**PARTICLES, "unit_of_measurement": "ppm"})
        await self.settle()
        self.assertEqual(study.air.pm25, 18)
        self.clock = self.hass.states.get(other).last_reported.timestamp() + 3601
        await self.advance(0, study)
        self.assertIsNone(study.air.pm25)
        self.assertEqual(self.calls, [])

    async def test_cooking_expedites_an_increase_only_after_a_minute(self):
        await self.source(10)
        study = await self.member()
        await self.enable(study, "purifier")
        await self.advance(0, study)
        self.assertEqual(self.speed(), 33)
        self.set(COOK, "on")
        await self.advance(59, study)
        self.assertEqual(self.speed(), 33)
        self.assertEqual(study.decisions["purifier"][1]["reason"], "cooking")
        await self.advance(1, study)
        self.assertEqual(self.speed(), 100)

    async def test_manual_override_during_shared_run_survives_disconnect_and_reload(self):
        await self.source(18)
        study = await self.member()
        await self.enable(study, "purifier")
        await self.advance(0, study)
        await self.hass.services.async_call("fan", "set_percentage", {"entity_id": FILTER, "percentage": 33},
                                            context=Context(user_id="operator"), blocking=True)
        self.set(DOOR, "off")
        await self.settle()
        self.assertTrue(study.held("purifier"))
        await self.hass.config_entries.async_reload(study.entry.entry_id)
        await self.settle()
        study = study.entry.runtime_data
        self.assertTrue(study.held("purifier"))
        await self.advance(3601, study)
        self.assertEqual(self.speed(), 33)
        self.assertEqual(len(self.calls), 2)

    async def test_sensor_unload_and_disabled_control_never_take_over_user_power(self):
        kitchen = await self.source(25)
        self.set(FILTER, "on", {**FAN, "percentage": 33})
        study = await self.member()
        await self.enable(study, "purifier")
        await self.advance(0, study)
        self.assertEqual(self.speed(), 100)
        await self.hass.config_entries.async_unload(kitchen.entry.entry_id)
        await self.settle()
        self.assertIsNone(study.air.pm25)
        self.assertEqual([c.service for c in self.calls], ["set_percentage"])
        await study.enable("purifier", False)
        await self.hass.config_entries.async_setup(kitchen.entry.entry_id)
        await self.settle()
        self.set(PM, "3", PARTICLES)
        await self.advance(601, study)
        self.assertEqual(study.decisions["purifier"][0], "would_turn_off")
        self.assertEqual(self.speed(), 100)

    async def test_outdoor_smoke_or_incomplete_data_veto_opening_without_hiding_co2(self):
        outside, second = "sensor.outside", "sensor.outside_two"
        self.set("sensor.co2", "1200", {"device_class": "carbon_dioxide", "unit_of_measurement": "ppm"})
        self.set(outside, "5", PARTICLES)
        self.set(second, "5", PARTICLES)
        room = await self.add_room("Lounge", {"presence": [PRESENCE], "air": {"co2": ["sensor.co2"]},
                                   "shared_air": {"outdoor_pm25": [outside, second], "smoke_limit": 22}})
        advisory = self.entity(room, "sensor", "ventilation")
        self.assertTrue(self.hass.states.is_state(advisory, "ventilate"))
        self.set(second, "unavailable")
        await self.settle()
        self.assertTrue(self.hass.states.is_state(advisory, "unknown"))
        self.set(outside, "22", PARTICLES)
        await self.settle()
        state = self.hass.states.get(advisory)
        self.assertEqual(state.state, "keep_closed")
        self.assertEqual(state.attributes["reasons"], ["co2_high", "outdoor_smoke"])
        self.assertEqual(state.attributes["outdoor_pm25"], 22)
        self.assertFalse(self.calls)
