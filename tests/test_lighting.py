"""Exercise control ownership, recovery, adaptation, and the editable room flow."""

from harness import CoreCase
from test_entry import BUTTON, LIGHT, MODES, MOTION


class TestLighting(CoreCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.set(LIGHT, "off", MODES)
        self.set(MOTION, "off")
        self.record("light", ["turn_on", "turn_off"])

    async def room(self, **options):
        room = await self.add_room("Library", {"presence": [MOTION], "lights": [LIGHT], **options})
        await self.enable(room, "lighting")
        self.set("sun.sun", "above_horizon", {"elevation": 45})
        return room

    async def test_off_beats_sticky_context_and_timer(self):
        room = await self.room(hold=10)
        self.set(MOTION, "on")
        await self.settle()
        ctx = self.calls[0].context
        self.set(LIGHT, "on", {**MODES, "brightness": 255, "color_temp_kelvin": 4500}, context=ctx)
        await self.settle()
        self.set(LIGHT, "off", MODES, context=ctx)
        await self.settle()
        self.assertTrue(room.held("lighting"))
        room.now = lambda: room.next_adjust + 400
        room.tick(None)
        await self.settle()
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(room.held("lighting"))

    async def test_switch_and_entry_same_loop(self):
        self.set(BUTTON, "unknown")
        room = await self.room(buttons=[BUTTON])
        self.set(MOTION, "on")
        self.set(BUTTON, "2026-01-02T13:00:15Z", {"event_type": "initial_press"})
        await self.settle()
        self.assertTrue(room.held("lighting"))
        self.assertFalse(self.calls)

    async def test_timer_adjusts_only_lit_members(self):
        other = "light.second"
        self.set(other, "off", MODES)
        self.set(LIGHT, "on", {**MODES, "brightness": 70, "color_temp_kelvin": 2200})
        self.set("light.pair", "on", {"entity_id": [LIGHT, other]})
        room = await self.room(lights=["light.pair"])
        self.set(MOTION, "on")
        await self.settle()
        self.assertFalse(self.calls)
        now = room.now() + 360
        room.now = lambda: now
        room.tick(None)
        await self.settle()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0].data["entity_id"], [LIGHT])
        self.assertEqual(self.calls[0].data["color_temp_kelvin"], 4500)
        self.assertEqual(self.calls[0].data["brightness_pct"], 100)

    async def test_unknown_recovery_sleep_and_daylight(self):
        sleep, lux = "input_boolean.sleep", "sensor.desk_lux"
        self.set(sleep, "on")
        self.set(lux, "150", {"device_class": "illuminance", "unit_of_measurement": "lx"})
        room = await self.room(sleep=[sleep], illuminance=[lux])
        self.set(MOTION, "on")
        await self.settle()
        self.assertEqual(room.decisions["lighting"][1]["reason"], "sleep_or_unknown")
        self.set(sleep, "off")
        self.set(MOTION, "off")
        await self.settle()
        room.vacancy_cancel()
        room.vacated(None)
        await self.settle()
        self.set(MOTION, "on")
        await self.settle()
        self.assertEqual(room.decisions["lighting"][1]["reason"], "daylight")
        self.set(MOTION, "unavailable")
        await self.settle()
        self.assertIsNone(room.occupied)
        self.set(lux, "12", {"device_class": "illuminance", "unit_of_measurement": "lx"})
        self.set(MOTION, "on")
        await self.settle()
        self.assertFalse(self.calls)

    async def test_duplicate_and_changed_groups_cannot_control_relay(self):
        group, feed = "light.group", "light.feed"
        self.set(feed, "on", {"supported_color_modes": {"onoff"}})
        self.set(group, "off", {"entity_id": [LIGHT, feed]})
        await self.add_room("Bad", {"presence": [MOTION], "lights": [group], "protected": [feed]}, "protected_light")
        self.set(group, "off", {"entity_id": [LIGHT]})
        await self.room(lights=[group], protected=[feed])
        await self.add_room("Duplicate", {"presence": [MOTION], "lights": [LIGHT]}, "already_owned")
        self.set(group, "off", {"entity_id": [LIGHT, feed]})
        self.set(MOTION, "on")
        await self.settle()
        self.assertFalse(self.calls)

    async def test_scene_hold_persists_but_edit_disarms(self):
        room = await self.room()
        self.set(LIGHT, "on", {**MODES, "color_mode": "xy", "xy_color": (0.4, 0.2)})
        await self.settle()
        entry = room.entry
        await self.hass.config_entries.async_reload(entry.entry_id)
        await self.settle()
        self.assertTrue(entry.runtime_data.held("lighting"))
        self.assertTrue(entry.runtime_data.active["lighting"])
        manager = self.hass.config_entries.options
        form = await manager.async_init(entry.entry_id)
        self.assertEqual(form["step_id"], "room")
        result = await manager.async_configure(form["flow_id"], {"presence": [MOTION], "lights": [LIGHT], "hold": 35})
        self.assertEqual(result["type"], "create_entry")
        await self.settle()
        self.assertEqual(entry.runtime_data.cfg["hold"], 35)
        self.assertFalse(entry.runtime_data.active.get("lighting"))
        self.assertFalse(self.calls)
