"""Air controls when device feedback, sensor reports and schedules overlap."""

import asyncio

from homeassistant.core import Context
from homeassistant.helpers import device_registry, entity_registry

from test_air_path import AirCase, COOK, DOOR, FILTER, PARTICLES, PM
from test_comfort import FAN, PRESENCE, TEMP


class TestAirTransitions(AirCase):
    async def test_foreign_and_restored_reports_never_transfer_ownership(self):
        self.record("fan", ["turn_on"])
        await self.source(24)
        study = await self.member()
        await self.enable(study, "purifier")
        for ctx, attrs in ((Context(user_id="operator"), {}), (Context(parent_id="automation"), {}),
                           (Context(), {"restored": True})):
            with self.subTest(context=ctx, attrs=attrs):
                self.set(DOOR, "on")
                self.set(FILTER, "off", FAN)
                await self.settle()
                study.resume()
                await self.advance(601, study)
                self.assertEqual(self.calls[-1].service, "turn_on")
                self.set(FILTER, "on", {**FAN, "percentage": 100, **attrs}, context=ctx)
                self.set(DOOR, "off")
                await self.settle()
                self.assertTrue(study.held("purifier"))
                self.assertEqual(self.speed(), 100)
                self.assertNotIn("purifier_run", study.saved)
        self.assertEqual([c.service for c in self.calls], ["turn_on"] * 3)

    async def test_door_closes_during_a_slow_but_confirmed_start(self):
        started, finish = asyncio.Event(), asyncio.Event()

        async def delayed(call):
            self.calls.append(call)
            started.set()
            await finish.wait()
            self.feedback(call)
            # Deliver the report while the service is still in flight.
            await asyncio.sleep(0)
            await asyncio.sleep(0)

        self.hass.services.async_register("fan", "turn_on", delayed)
        await self.source(24)
        study = await self.member()
        await self.enable(study, "purifier")
        study.tick(None)
        async with asyncio.timeout(3):
            await started.wait()
            self.set(DOOR, "off")
            self.clock += 20
            await asyncio.sleep(0)
            finish.set()
            await self.settle()
        self.assertFalse(study.held("purifier"))
        self.assertEqual([c.service for c in self.calls], ["turn_on", "turn_off"])
        self.assertEqual(self.speed(), 0)

    async def test_mqtt_restore_needs_another_report_before_sharing_or_advising(self):
        registry = entity_registry.async_get(self.hass)
        door = registry.async_get_or_create("binary_sensor", "mqtt", "opening", original_device_class="door").entity_id
        outdoor = registry.async_get_or_create("sensor", "mqtt", "outdoor", original_device_class="pm25").entity_id
        indoor = registry.async_get_or_create("sensor", "mqtt", "indoor", original_device_class="pm25").entity_id
        self.set(door, "on", {"device_class": "door"})
        self.set(outdoor, "5", PARTICLES)
        self.set(indoor, "24", PARTICLES)
        self.set("sensor.gas", "1200", {"device_class": "carbon_dioxide", "unit_of_measurement": "ppm"})
        await self.add_room("Pantry", {"presence": [PRESENCE], "air": {"pm25": [indoor]},
                             "shared_air": {"airspace": "West"}})
        study = await self.add_room("Study", {"presence": [PRESENCE], "air": {"purifier": FILTER, "co2": ["sensor.gas"]},
                                    "shared_air": {"airspace": "West", "doors": [door], "outdoor_pm25": [outdoor]}})
        await self.enable(study, "purifier")
        await self.advance(0, study)
        advice = self.entity(study, "sensor", "ventilation")
        self.assertEqual(self.hass.states.get(advice).state, "unknown")
        self.assertEqual(study.air.doors, "unknown")
        self.assertIsNone(study.air.pm25)
        self.set(door, "on", {"device_class": "door", "battery": 88})
        self.set(outdoor, "5", PARTICLES)  # Fresh report with an unchanged value.
        await self.settle()
        self.assertEqual(study.air.doors, "unknown")
        self.assertEqual(self.hass.states.get(advice).state, "ventilate")
        self.set(door, "off", {"device_class": "door"})
        self.set(door, "on", {"device_class": "door"})
        await self.settle()
        self.assertEqual(study.air.doors, "open")
        self.assertFalse(self.calls)
        self.set(indoor, "24", PARTICLES)
        await self.settle()
        self.assertEqual(self.speed(), 100)
        self.set(outdoor, "unavailable")
        self.set(outdoor, "5", PARTICLES)
        await self.settle()
        self.assertEqual(self.hass.states.get(advice).state, "unknown")
        self.set(outdoor, "42", PARTICLES)
        await self.settle()
        self.assertEqual(self.hass.states.get(advice).state, "keep_closed")

    async def test_bedtime_can_only_reduce_an_owned_run_on_unknown_sleep(self):
        bed = "binary_sensor.sleeping"
        self.set(bed, "off")
        self.set(PM, "25", PARTICLES)
        room = await self.add_room("East", {"presence": [PRESENCE], "sleep": [bed],
            "night": {"bedtime": "23:55", "night_end": "07:00"},
            "air": {"purifier": FILTER, "pm25": [PM], "preclean_minutes": 15, "sleep_exception": 35}})
        await self.enable(room, "purifier")
        await self.advance(0, room)
        self.assertEqual(self.speed(), 100)
        self.set(bed, "unavailable")
        await self.advance(300, room)
        self.assertEqual(self.speed(), 33)
        self.set(PM, "50", PARTICLES)
        await self.advance(605, room)
        self.assertEqual(self.speed(), 33)
        self.assertEqual(len(self.calls), 2)

    async def test_isolated_room_uses_local_dwell_and_local_loss_does_not_stop_it(self):
        await self.source(40)
        self.set(DOOR, "off", {"device_class": "door"})
        self.set("sensor.local", "11", PARTICLES)
        room = await self.member(pm25=["sensor.local"])
        await self.enable(room, "purifier")
        await self.advance(0, room)
        self.set("sensor.local", "25", PARTICLES)
        await self.advance(60, room)
        self.assertEqual(self.speed(), 33)
        await self.advance(540, room)
        self.assertEqual(self.speed(), 100)
        self.set("sensor.local", "unavailable")
        await self.advance(605, room)
        self.assertEqual(self.speed(), 100)
        self.assertEqual(len(self.calls), 2)

    async def test_reload_during_exception_band_with_and_without_a_new_command(self):
        bed = "binary_sensor.sleeping"
        self.set(bed, "off")
        self.set(PM, "36", PARTICLES)
        room = await self.add_room("West", {"presence": [PRESENCE], "sleep": [bed],
            "air": {"purifier": FILTER, "pm25": [PM], "sleep_exception": 35}})
        await self.enable(room, "purifier")
        await self.advance(0, room)
        self.set(bed, "on")  # Already high: crossing the exception triggers no new service.
        await self.settle()
        for i in range(2):
            if i:
                self.set(PM, "35", PARTICLES)
                await self.advance(61, room)
                self.assertEqual(self.speed(), 100)
            self.set(PM, "34", PARTICLES)
            await self.settle()
            await self.hass.config_entries.async_reload(room.entry.entry_id)
            await self.settle()
            room = room.entry.runtime_data
            await self.advance(0, room)
            self.assertEqual(self.speed(), 100)
            self.set(PM, "33", PARTICLES)
            await self.settle()
            self.assertEqual(self.speed(), 33)

    async def test_new_regime_without_another_action_does_not_teach_the_wrong_target(self):
        self.set(PM, "19", PARTICLES)
        self.set("binary_sensor.asleep", "off")
        room = await self.add_room("Room", {"presence": [PRESENCE], "sleep": ["binary_sensor.asleep"],
            "air": {"pm25": [PM], "purifier": FILTER, "sleep_speed": "medium"},
            "shared_air": {"cooking": COOK}})
        await self.enable(room, "purifier")
        await self.advance(0, room)
        self.assertEqual(self.speed(), 66)
        self.set("binary_sensor.asleep", "on")
        await self.settle()
        self.assertEqual(len(self.calls), 1)
        await self.hass.services.async_call("fan", "turn_off", {"entity_id": FILTER}, blocking=True,
                                            context=Context(user_id="operator"))
        await self.advance(121, room)
        self.assertTrue(room.held("purifier"))
        self.assertFalse(room.saved.get("air_corrections"))

    async def test_cooking_signal_and_zone_thermostat_cannot_share_a_device_in_either_order(self):
        self.set(TEMP, "70", {"device_class": "temperature", "unit_of_measurement": "°F"})
        hall = await self.add_room("Hall", {"presence": [PRESENCE], "comfort": {"temperature": [TEMP]}})
        device = device_registry.async_get(self.hass).async_get_or_create(
            config_entry_id=hall.entry.entry_id, identifiers={("example", "plant")})
        er = entity_registry.async_get(self.hass)
        thermostat = er.async_get_or_create("climate", "test", "heating", device_id=device.id).entity_id
        signal = er.async_get_or_create("binary_sensor", "test", "heat", device_id=device.id).entity_id
        body = {"presence": [PRESENCE], "air": {"pm25": [PM]}, "shared_air": {"cooking": signal}}
        zone = await self.add_zone("Main", thermostat, [hall], hall)
        await self.add_room("Kitchen", body, "feedback")
        await self.hass.config_entries.async_remove(zone.entry.entry_id)
        await self.settle()
        await self.add_room("Dining", body)
        await self.add_zone("Main", thermostat, [hall], hall, error="feedback")
