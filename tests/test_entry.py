"""Home Aware entry path in a real Home Assistant instance."""

import unittest

import probatio
from homeassistant.helpers.config_validation import custom_serializer

from custom_components.home_aware.forms import optional_sections
from harness import CoreCase

LIGHT = "light.reading_lamp"
MOTION = "binary_sensor.study_motion"
BUTTON = "event.wall_button"
MODES = {"supported_color_modes": {"color_temp", "xy"}, "min_color_temp_kelvin": 2000,
         "max_color_temp_kelvin": 5000, "color_mode": "color_temp"}


class TestRoomForm(unittest.TestCase):
    def test_collapsed_sections_are_submittable_without_opening_them(self):
        for unit in ("°C", "°F"):
            sections = probatio.Schema(optional_sections(unit))
            serialized = probatio.to_field_list(sections, custom_serializer=custom_serializer)
            for group in serialized:
                defaults = group["default"]
                for field in group["schema"]:
                    if field["required"]:
                        self.assertIn(field["name"], defaults, group["name"])
                self.assertLess(defaults.get("low", 0), defaults.get("high", 1))
            self.assertEqual(sections({}), {g["name"]: g["default"] for g in serialized})


class TestEntry(CoreCase):
    async def test_single_press(self):
        self.set(LIGHT, "off", MODES)
        self.set(MOTION, "off")
        self.set(BUTTON, "unknown")
        self.set("light.feed", "on", {"supported_color_modes": {"onoff"}})
        self.set("light.desk", "off", {"entity_id": [LIGHT]})
        self.record("light", ["turn_on", "turn_off"])
        room = await self.add_room("Study", {"presence": [MOTION], "lights": ["light.desk", LIGHT],
                                            "protected": ["light.feed"], "buttons": [BUTTON]})
        self.set("sun.sun", "below_horizon", {"elevation": -10})
        self.set(MOTION, "on")
        await self.settle()
        self.assertEqual(self.calls, [])
        decision = self.entity(room, "sensor", "lighting_decision")
        self.assertTrue(self.hass.states.is_state(decision, "would_turn_on"), room.decisions)
        self.assertTrue(self.hass.states.is_state(self.entity(room, "binary_sensor", "occupancy"), "on"))
        self.set(MOTION, "off")
        await self.settle()
        self.assertTrue(room.occupied)
        room.vacancy_cancel()
        room.vacated(None)
        await self.settle()
        await self.enable(room, "lighting")
        self.set(MOTION, "on")
        await self.settle()
        self.assertEqual(len(self.calls), 1)
        on = self.calls[0]
        self.assertEqual(on.service, "turn_on")
        self.assertEqual(dict(on.data), {"entity_id": [LIGHT], "brightness_pct": 25, "color_temp_kelvin": 2200})
        self.set(LIGHT, "on", {**MODES, "brightness": 64, "color_temp_kelvin": 2200}, context=on.context)
        await self.settle()
        self.assertFalse(room.held("lighting"))
        self.set("sun.sun", "above_horizon", {"elevation": 40})
        room.now = lambda: self.hass.states.get(LIGHT).last_updated.timestamp() + 60
        self.set(BUTTON, "2026-01-01T00:00:01Z", {"event_type": "initial_press"})
        await self.settle()
        room.evaluate_light("adjust")
        await self.settle()
        self.assertTrue(room.held("lighting"))
        self.assertEqual(len(self.calls), 1)
        self.set(LIGHT, "off", MODES, context=on.context)
        self.set(MOTION, "off")
        await self.settle()
        self.set(MOTION, "on")
        await self.settle()
        room.tick(None)
        await self.settle()
        self.assertEqual(len(self.calls), 1)
        print("observe=0 entry=1 after_off=0")
