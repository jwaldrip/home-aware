"""End-to-end room routines on a disposable Home Assistant event bus."""

from datetime import datetime, timezone
from unittest.mock import patch

from homeassistant.core import Context

from harness import CoreCase
from test_entry import LIGHT, MODES, MOTION


class TestRoomRoutinesInCore(CoreCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.clock = datetime(2026, 1, 2, 18, 59, tzinfo=timezone.utc).timestamp()
        self.enterContext(patch("custom_components.home_aware.room.time", lambda: self.clock))
        self.set("sun.sun", "above_horizon", {"elevation": 30})
        self.record("light", ["turn_on", "turn_off"])

    async def test_independent_bedtimes_and_actual_sleep_override(self):
        player, tonight, morning = "media_player.sounds", "input_boolean.stay", "input_boolean.stayed"
        self.set(player, "idle", {"current_favorite_name": "Hush"})
        self.set(tonight, "off")
        self.set(morning, "off")
        left, right, single = "binary_sensor.left", "binary_sensor.right", "binary_sensor.single"
        for eid in (left, right, single):
            self.set(eid, "off")
        rooms = []
        for name, start, sleep, opts in (("East", "19:00", [], {"sleep_source": player}),
                                          ("Study", "20:30", [single], {"bedtime_when": tonight, "morning_when": morning}),
                                          ("Suite", "22:00", [left, right], {})):
            bulb, motion = "light." + name.lower(), "binary_sensor." + name.lower()
            self.set(bulb, "off", MODES)
            self.set(motion, "off")
            rooms.append(await self.add_room(name, {"presence": [motion], "lights": [bulb], "sleep": sleep,
                "night": {"bedtime": start, "night_end": "08:00", **opts}}))
        east, study, suite = rooms
        self.clock += 60
        self.assertEqual([r.awareness.night() for r in rooms], [True, False, False])
        self.set("binary_sensor.east", "on")
        await self.settle()
        self.assertEqual(east.decisions["lighting"][1]["parameters"]["brightness_pct"], 10)
        self.set(player, "playing", {"current_favorite_name": "Hush"})
        await self.settle()
        east.evaluate_light("enter")
        self.assertEqual(east.decisions["lighting"][1]["reason"], "sleep_or_unknown")
        self.clock += 90 * 60
        self.set(single, "on")
        self.set("binary_sensor.study", "on")
        await self.settle()
        self.assertEqual(study.decisions["lighting"][1]["parameters"]["brightness_pct"], 100)
        self.set(tonight, "on")
        await self.settle()
        self.assertTrue(study.awareness.night())
        self.assertTrue(study.awareness.sleeping())
        self.clock += 90 * 60
        self.assertTrue(suite.awareness.night())
        for side in (right, left):
            self.set(side, "on")
            self.assertTrue(suite.awareness.sleeping())
            self.set(side, "off")
        self.clock += 8 * 3600
        self.set(tonight, "off")
        self.set(morning, "on")
        self.assertTrue(study.awareness.night())
        await self.settle()
        self.clock += 2 * 3600
        self.assertFalse(study.awareness.night())
        self.assertTrue(study.awareness.sleeping())
        self.set(single, "off")
        await self.settle()
        self.assertFalse(study.awareness.sleeping())
        self.assertFalse(self.calls)

    async def test_disabled_ramp_does_not_forget_an_ordinary_light_change(self):
        self.set(MOTION, "off")
        self.set(LIGHT, "off", MODES)
        room = await self.add_room("Desk", {"presence": [MOTION], "lights": [LIGHT],
            "wake": {"plans": [{"label": "Personal plan", "fallback": "06:01"},
                               {"label": "Hidden appointment", "fallback": "08:02"}]}})
        sensor = self.hass.states.get(self.entity(room, "sensor", "next_wake"))
        self.assertEqual(sensor.attributes["schedule_status"], "scheduled")
        self.assertNotIn("plans", sensor.attributes)
        self.assertNotIn("Hidden appointment", str(sensor.attributes))
        self.assertNotIn("08:02", str(sensor.attributes))
        await self.enable(room, "lighting")
        await self.enable(room, "wake")
        self.set(MOTION, "on")
        await self.settle()
        await room.enable("wake", False)
        self.set(LIGHT, "on", {**MODES, "brightness": 255, "color_temp_kelvin": 4500},
                 context=self.calls[-1].context)
        await self.settle()
        self.assertFalse(room.held("lighting"))
        self.assertEqual(len(self.calls), 1)

    async def test_contact_pulses_and_appliance_only_extends_recent_use(self):
        door, appliance = "binary_sensor.cabinet", "input_boolean.task"
        self.set(door, "off")
        self.set(appliance, "off")
        self.set(LIGHT, "off", MODES)
        room = await self.add_room("Utility", {"activity": {"pulse": [door], "sustain": [appliance],
                                                            "activity_limit": 3}, "lights": [LIGHT]})
        await self.enable(room, "lighting")
        self.set(appliance, "on")
        await self.settle()
        self.assertFalse(self.calls)
        self.set(door, "on")
        await self.settle()
        self.assertEqual([c.service for c in self.calls], ["turn_on"])
        self.clock += 60
        room.tick(None)
        self.assertTrue(room.occupied)
        self.assertIsNone(room.vacancy_cancel)
        self.clock += 121
        room.tick(None)
        self.assertIsNotNone(room.vacancy_cancel)
        room.vacancy_cancel()
        room.vacated(None)
        await self.settle()
        self.assertFalse(room.occupied)
        self.assertEqual(len(self.calls), 1)

    async def test_confirmed_brightness_corrections_show_advice_without_rewriting(self):
        self.set(LIGHT, "off", MODES)
        self.set(MOTION, "off")
        room = await self.add_room("Workroom", {"presence": [MOTION], "lights": [LIGHT]})
        await self.enable(room, "lighting")
        sensor = self.entity(room, "sensor", "lighting_suggestion")
        for index in range(3):
            self.set(MOTION, "on")
            await self.settle()
            call = self.calls[-1]
            self.assertEqual(call.data["brightness_pct"], 100)
            self.set(LIGHT, "on", {**MODES, "brightness": 255, "color_temp_kelvin": 4500}, context=call.context)
            await self.settle()
            self.clock += 30
            user = Context(user_id="user")
            await self.hass.services.async_call("light", "turn_on", {"entity_id": LIGHT, "brightness_pct": 60},
                                                blocking=True, context=user)
            self.set(LIGHT, "on", {**MODES, "brightness": 153, "color_temp_kelvin": 4500}, context=user)
            await self.settle()
            self.clock += 121
            room.tick(None)
            await self.settle()
            self.assertTrue(self.hass.states.is_state(sensor, "1" if index == 2 else "0"))
            self.set(LIGHT, "off", MODES)
            self.set(MOTION, "off")
            await self.settle()
            room.vacancy_cancel()
            room.vacated(None)
            await self.settle()
            self.clock += 86400 - 151
        await self.hass.config_entries.async_reload(room.entry.entry_id)
        await self.settle()
        self.assertEqual(self.hass.states.get(sensor).attributes["suggestions"], [
            {"setting": "day_brightness", "current": 100, "target": 60, "unit": "%", "observations": 3}])
        self.assertEqual(room.entry.options["day_brightness"], 100)
        self.assertEqual(len(self.calls), 6)
        clear = self.entity(room.entry.runtime_data, "button", "dismiss_suggestions")
        await self.hass.services.async_call("button", "press", {"entity_id": clear}, blocking=True)
        await self.settle()
        self.assertTrue(self.hass.states.is_state(sensor, "0"))
