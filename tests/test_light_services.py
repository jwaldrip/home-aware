"""Drive the actual light integration with two simulated lamps of different types."""

from homeassistant.components.light import ColorMode, DATA_COMPONENT, LightEntity
from homeassistant.setup import async_setup_component

from harness import CoreCase


class Lamp(LightEntity):
    _attr_should_poll = False
    _attr_is_on = False
    _attr_min_color_temp_kelvin = 2000
    _attr_max_color_temp_kelvin = 5000

    def __init__(self, name, mode):
        self._attr_name = name
        self._attr_supported_color_modes = {mode}
        self._attr_color_mode = mode
        self.commands = []

    async def async_turn_on(self, **kwargs):
        self.commands.append(("on", kwargs))
        self._attr_is_on = True
        self._attr_brightness = kwargs.get("brightness")
        self._attr_color_temp_kelvin = kwargs.get("color_temp_kelvin")
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs):
        self.commands.append(("off", kwargs))
        self._attr_is_on = False
        self.async_write_ha_state()


class TestLightServices(CoreCase):
    async def test_mixed_capability_and_single_manual_off(self):
        self.assertTrue(await async_setup_component(self.hass, "light", {}))
        white = Lamp("Tunable", ColorMode.COLOR_TEMP)
        dimmer = Lamp("Pendant", ColorMode.BRIGHTNESS)
        await self.hass.data[DATA_COMPONENT].async_add_entities([white, dimmer])
        motion = "binary_sensor.pir"
        self.set(motion, "off")
        room = await self.add_room("Den", {"presence": [motion], "lights": [white.entity_id, dimmer.entity_id]})
        await self.enable(room, "lighting")
        self.set("sun.sun", "below_horizon", {"elevation": -12})
        self.set(motion, "on")
        await self.settle()
        self.assertEqual(white.commands, [("on", {"brightness": 64, "color_temp_kelvin": 2200})])
        self.assertEqual(dimmer.commands, [("on", {"brightness": 64})])
        self.assertFalse(room.held("lighting"))
        await self.hass.services.async_call("light", "turn_off", {"entity_id": white.entity_id}, blocking=True)
        await self.settle()
        self.assertTrue(room.held("lighting"))
        self.set("sun.sun", "above_horizon", {"elevation": 30})
        now = room.now() + 350
        room.now = lambda: now
        room.tick(None)
        await self.settle()
        self.assertTrue(self.hass.states.is_state(white.entity_id, "off"))
        self.assertEqual([cmd for cmd, _ in white.commands], ["on", "off"])
        self.assertEqual(len(dimmer.commands), 1)
