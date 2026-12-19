"""Scheduled and manual room-air transitions, including real service feedback."""

from homeassistant.core import Context

from test_air_path import AirCase, DOOR, FILTER, PARTICLES, PM
from test_comfort import FAN, PRESENCE

STAY = "input_boolean.tonight"
BED = "binary_sensor.in_bed"


class TestFiltration(AirCase):
    async def bedroom(self, *, monitored=True, **air):
        self.set(STAY, "on")
        self.set(BED, "off")
        if monitored:
            air["pm25"] = [PM]
        return await self.add_room("Bedroom", {"presence": [PRESENCE], "sleep": [BED],
            "night": {"bedtime": "00:05", "night_end": "07:00", "bedtime_when": STAY},
            "air": {"purifier": FILTER, "preclean_minutes": 15, **air}})

    async def test_bedrooms_use_separate_schedules_and_stop_at_bedtime_without_pm(self):
        room = await self.bedroom(monitored=False)
        self.set("fan.north", "off", FAN)
        north = await self.add_room("North", {"presence": [PRESENCE],
            "night": {"bedtime": "00:25", "night_end": "06:00"},
            "air": {"purifier": "fan.north", "preclean_minutes": 15}})
        self.assertEqual(room.decisions["purifier"][1]["regime"], "preclean")
        self.assertIsNone(room.decisions["purifier"][1]["pm25"])
        self.assertEqual(self.calls, [])
        for member in (room, north):
            await self.enable(member, "purifier")
        await self.advance(0, room, north)
        self.assertEqual((self.speed(), self.speed("fan.north")), (66, 0))
        await self.hass.config_entries.async_reload(room.entry.entry_id)
        await self.settle()
        room = room.entry.runtime_data
        self.assertTrue(room.active["purifier"])
        self.assertEqual(len(self.calls), 1)
        await self.advance(15 * 60, room, north)
        self.assertEqual(self.speed(), 0)
        await self.advance(5 * 60, room, north)
        self.assertEqual((self.speed(), self.speed("fan.north")), (0, 66))
        self.assertEqual([c.service for c in self.calls], ["turn_on", "turn_off", "turn_on"])

    async def test_stay_off_unknown_then_early_sleep_at_zero_particles(self):
        self.set(PM, "0", PARTICLES)
        room = await self.bedroom()
        await self.enable(room, "purifier")
        for state in ("off", "unavailable"):
            self.set(STAY, state)
            await self.settle()
            self.assertFalse(self.calls)
        self.set(STAY, "on")
        await self.settle()
        self.assertEqual(self.speed(), 66)
        self.set(BED, "on")
        await self.settle()
        self.assertEqual(self.speed(), 0)
        self.assertEqual([c.service for c in self.calls], ["turn_on", "turn_off"])

    async def test_sleep_reduction_exception_release_and_manual_preemption(self):
        self.set(PM, "23", PARTICLES)
        room = await self.bedroom(sleep_exception=35)
        await self.enable(room, "purifier")
        await self.advance(0, room)
        self.assertEqual(self.speed(), 100)
        self.set(BED, "on")
        await self.settle()
        self.assertEqual(self.speed(), 33)
        self.set(PM, "35", PARTICLES)
        await self.advance(60, room)
        self.assertEqual(self.speed(), 100)
        self.set(PM, "34", PARTICLES)
        await self.settle()
        self.assertEqual(self.speed(), 100)
        self.set(PM, "33", PARTICLES)
        await self.settle()
        self.assertEqual(self.speed(), 33)
        self.set(FILTER, "off", FAN)
        self.set(PM, "95", PARTICLES)
        await self.advance(605, room)
        self.assertTrue(room.held("purifier"))
        self.assertEqual(self.speed(), 0)

    async def test_sleep_cannot_enter_exception_from_an_awake_high_speed(self):
        self.set(PM, "34", PARTICLES)
        room = await self.bedroom(sleep_exception=35)
        await self.enable(room, "purifier")
        await self.advance(0, room)
        self.assertEqual(self.speed(), 100)
        self.set(BED, "on")
        await self.settle()
        self.assertEqual(self.speed(), 33)

    async def test_unacknowledged_start_cannot_claim_or_repeat_a_run(self):
        self.record("fan", ["turn_on"])
        room = await self.bedroom(monitored=False)
        await self.enable(room, "purifier")
        await self.advance(0, room)
        await self.advance(30, room)
        self.assertTrue(room.held("purifier"))
        self.assertEqual(room.holds["purifier"]["source"], "purifier_unconfirmed")
        self.assertEqual([c.service for c in self.calls], ["turn_on"])

    async def test_scheduled_control_off_leaves_power_and_drops_cleanup_claim(self):
        room = await self.bedroom(monitored=False)
        await self.enable(room, "purifier")
        await self.advance(0, room)
        await room.enable("purifier", False)
        await self.advance(16 * 60, room)
        self.assertEqual(self.speed(), 66)
        await room.enable("purifier", True)
        await self.advance(0, room)
        self.assertEqual([c.service for c in self.calls], ["turn_on"])

    async def test_offline_panel_change_is_held_before_any_cleanup(self):
        await self.source(26)
        study = await self.member()
        await self.enable(study, "purifier")
        await self.advance(0, study)
        entry = study.entry
        await self.hass.config_entries.async_unload(entry.entry_id)
        self.set(FILTER, "on", {**FAN, "percentage": 33})
        self.set(DOOR, "off")
        await self.hass.config_entries.async_setup(entry.entry_id)
        await self.settle()
        self.assertTrue(entry.runtime_data.held("purifier"))
        self.assertEqual(self.speed(), 33)
        self.assertEqual(len(self.calls), 1)

    async def test_repeated_confirmed_speed_changes_create_only_advice(self):
        self.set(PM, "19", PARTICLES)
        room = await self.add_room("Reading", {"presence": [PRESENCE], "air": {"purifier": FILTER, "pm25": [PM]}})
        sensor = self.entity(room, "sensor", "air_suggestion")
        await self.enable(room, "purifier")
        for day in range(3):
            await self.advance(86400 if day else 0, room)
            self.assertEqual(self.speed(), 66)
            await self.hass.services.async_call("fan", "set_percentage", {"entity_id": FILTER, "percentage": 33},
                                                blocking=True, context=Context(user_id="operator"))
            await self.settle()
            self.assertTrue(room.held("purifier"))
            await self.advance(121, room)
            self.assertEqual(self.hass.states.get(sensor).state, "1" if day == 2 else "0")
        advice, = self.hass.states.get(sensor).attributes["suggestions"]
        self.assertEqual(advice["setting"], "pm_target")
        self.assertGreater(advice["target"], 10)
        self.assertEqual(room.entry.options["air"]["pm_target"], 10)
        self.assertEqual(len(self.calls), 6)
        await self.hass.config_entries.async_reload(room.entry.entry_id)
        await self.settle()
        self.assertEqual(self.hass.states.get(sensor).attributes["suggestions"], [advice])
        clear = self.entity(room.entry.runtime_data, "button", "dismiss_air_suggestions")
        await self.hass.services.async_call("button", "press", {"entity_id": clear}, blocking=True)
        await self.settle()
        self.assertEqual(self.hass.states.get(sensor).state, "0")
        self.assertEqual(len(self.calls), 6)
