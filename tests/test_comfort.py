"""Room inputs through Core to shared and dedicated actuators."""

from homeassistant.core import State

from custom_components.home_aware.covers import plan_blind, plan_vent
from custom_components.home_aware.measurements import measure
from harness import CoreCase

THERMO = "climate.central"
PRESENCE = "binary_sensor.occupied"
TEMP = "sensor.air_temperature"
THERMO_ATTRS = {"temperature": 70, "current_temperature": 70, "min_temp": 60, "max_temp": 90,
                "target_temp_step": 1, "supported_features": 393, "hvac_action": "heating"}
FAN = {"supported_features": 57, "percentage_step": 100/3, "percentage": 0}


class TestComfort(CoreCase):
    def sample(self, eid, reading, cls="temperature", unit="°F"):
        self.set(eid, str(reading), {"device_class": cls, "unit_of_measurement": unit})

    async def test_shared_thermostat_and_manual_change(self):
        self.set(THERMO, "heat", THERMO_ATTRS)
        self.set(PRESENCE, "off")
        self.sample(TEMP, 65)
        self.sample("sensor.second", 20, unit="°C")
        self.sample("input_number.floor", 67)
        self.record("climate", ["set_temperature", "set_hvac_mode", "set_fan_mode", "turn_off"])
        rooms = []
        for name, temp in (("Library", TEMP), ("Den", "sensor.second")):
            room = await self.add_room(name, {"presence": [PRESENCE], "comfort": {
                "temperature": [temp], "thermostat": THERMO, "low_helper": "input_number.floor"}})
            rooms.append(room)
        first, second = rooms
        self.assertIs(first.zone, second.zone)
        self.set(PRESENCE, "on")
        await self.settle()
        self.assertEqual(self.calls, [])
        self.assertEqual(first.decisions["climate"][1]["parameters"], {"temperature": 72})
        for room in rooms:
            await self.enable(room, "climate")
        self.sample(TEMP, 64)
        await self.settle()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(dict(self.calls[0].data), {"entity_id": [THERMO], "temperature": 73})
        self.assertEqual(self.calls[0].service, "set_temperature")
        self.set(THERMO, "heat", {**THERMO_ATTRS, "temperature": 73})
        await self.settle()
        self.assertEqual(first.zone.data["base"], 70)
        self.assertFalse(first.held("climate"))
        self.sample(TEMP, 66)
        await self.settle()
        self.assertEqual(len(self.calls), 1, "Dwell must apply to both rooms")
        self.set(THERMO, "heat", {**THERMO_ATTRS, "temperature": 71})
        await self.settle()
        self.assertTrue(all(r.held("climate") for r in rooms))
        self.assertEqual(first.zone.data["base"], 71)
        self.assertEqual(len(self.calls), 1)

    async def test_off_mode_missing_input_and_permission(self):
        self.set(PRESENCE, "on")
        self.sample(TEMP, 60)
        self.set("input_boolean.allow", "off")
        self.set(THERMO, "off", THERMO_ATTRS)
        self.record("climate", ["set_temperature", "set_hvac_mode", "turn_on"])
        room = await self.add_room("Study", {"presence": [PRESENCE], "comfort": {
            "temperature": [TEMP], "thermostat": THERMO, "climate_enabled": "input_boolean.allow"}})
        await self.enable(room, "climate")
        room.tick(None)
        await self.settle()
        self.assertEqual(room.decisions["climate"][1]["reason"], "unsupported_or_off")
        self.set(THERMO, "heat", THERMO_ATTRS)
        await self.settle()
        room.resume()
        room.tick(None)
        await self.settle()
        self.assertEqual(room.decisions["climate"][1]["reason"], "disabled_by_helper")
        self.sample(TEMP, "unavailable")
        self.set("input_boolean.allow", "on")
        await self.settle()
        self.assertEqual(room.decisions["climate"][1]["reason"], "invalid_room_temperature")
        self.assertEqual(self.calls, [])

    async def test_fans_humidity_and_ventilation_are_independent(self):
        self.set(PRESENCE, "on")
        self.sample(TEMP, 79)
        self.sample("sensor.particles", 30, "pm25", "μg/m³")
        self.sample("sensor.humidity", 22, "humidity", "%")
        self.sample("sensor.carbon", 1250, "carbon_dioxide", "ppm")
        self.sample("sensor.solvents", 510, "volatile_organic_compounds_parts", "ppb")
        self.set("fan.ceiling", "off", FAN)
        self.set("fan.filter", "off", FAN)
        self.set("humidifier.vapor", "on", {"device_class": "humidifier", "humidity": 30,
                                         "min_humidity": 20, "max_humidity": 65})
        self.record("fan", ["turn_on", "turn_off", "set_percentage"])
        self.record("humidifier", ["set_humidity", "turn_on", "turn_off"])
        room = await self.add_room("Loft", {"presence": [PRESENCE], "comfort": {
            "temperature": [TEMP], "fan": "fan.ceiling"}, "air": {
                "humidity": ["sensor.humidity"], "pm25": ["sensor.particles"], "co2": ["sensor.carbon"],
                "voc": ["sensor.solvents"], "purifier": "fan.filter", "humidifier": "humidifier.vapor"}})
        room.tick(None)
        await self.settle()
        self.assertFalse(self.calls)
        guidance = self.entity(room, "sensor", "ventilation")
        self.assertTrue(self.hass.states.is_state(guidance, "ventilate"))
        self.assertEqual(set(room.advice), {"co2_high", "voc_high"})
        for scope in ("fan", "purifier", "humidifier"):
            await self.enable(room, scope)
        room.tick(None)
        await self.settle()
        self.assertEqual(len(self.calls), 3)
        calls = {c.data["entity_id"][0]: c for c in self.calls}
        self.assertEqual(calls["fan.ceiling"].data["percentage"], 100)
        self.assertEqual(calls["fan.filter"].data["percentage"], 100)
        self.assertEqual(calls["humidifier.vapor"].data["humidity"], 35)
        self.set("fan.filter", "on", {**FAN, "percentage": 100})
        self.set("fan.ceiling", "on", {**FAN, "percentage": 33})
        self.sample("sensor.particles", 2, "pm25", "µg/m³")
        await self.settle()
        self.assertTrue(room.held("fan"))
        self.assertFalse(room.held("purifier"))
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(room.decisions["purifier"][0], "waiting")

    async def test_sensor_selection_units_and_expiry(self):
        self.sample(TEMP, 68)
        self.sample("sensor.other", 22, unit="°C")
        self.sample("sensor.wrong", 58, unit="K")
        self.sample("sensor.soil", 42, "moisture", "%")
        ids = [TEMP, "sensor.other", "sensor.wrong", "sensor.soil"]
        now = self.hass.states.get(TEMP).last_reported.timestamp()
        self.assertEqual(measure(self.hass, "temperature", ids, now), 69.8)
        self.assertIsNone(measure(self.hass, "temperature", ids, now + 3700))
        self.assertIsNone(measure(self.hass, "humidity", ids, now))
        self.sample("sensor.carbon", 1200, "carbon_dioxide", "ppb")
        self.assertIsNone(measure(self.hass, "co2", ["sensor.carbon"], now))

    async def test_covers_gate_and_vent_direction(self):
        self.set(PRESENCE, "on")
        self.set(THERMO, "cool", {**THERMO_ATTRS, "hvac_action": "cooling"})
        self.sample(TEMP, 80)
        for role, pos in (("blind", 80), ("damper", 25), ("garage", 100)):
            self.set("cover." + role, "open", {"device_class": role, "supported_features": 4, "current_position": pos})
        self.record("cover", ["set_cover_position", "close_cover", "open_cover"])
        opts = {"presence": [PRESENCE], "comfort": {"temperature": [TEMP], "thermostat": THERMO}}
        await self.add_room("Unsafe", {**opts, "covers": {"blind": "cover.garage"}}, "unsafe_cover")
        room = await self.add_room("Sunroom", {**opts, "covers": {"blind": "cover.blind", "vent": "cover.damper"}})
        self.set("sun.sun", "above_horizon", {"elevation": 35})
        room.tick(None)
        await self.settle()
        self.assertFalse(self.calls)
        for scope in ("blind", "vent"):
            await self.enable(room, scope)
        room.tick(None)
        await self.settle()
        self.assertCountEqual([(c.data["entity_id"][0], c.data["position"]) for c in self.calls],
                              [("cover.blind", 20), ("cover.damper", 100)])
        curtain = self.hass.states.get("cover.blind")
        damper = self.hass.states.get("cover.damper")
        self.assertIsNone(plan_blind(curtain, 80, (68, 74), 35, True, 20)[1])
        self.assertIsNone(plan_blind(curtain, 60, (68, 74), -5, False, 20)[1])
        self.assertIsNone(plan_vent(damper, 60, (68, 74), self.hass.states.get(THERMO), True)[1])
        self.assertIsNone(plan_vent(curtain, 80, (68, 74), self.hass.states.get(THERMO), True)[1])
        for kind in ("garage", "gate", "window", "door", "awning", "damper"):
            unsafe = State("cover.unsuitable", "open", {**curtain.attributes, "device_class": kind})
            self.assertIsNone(plan_blind(unsafe, 80, (68, 74), 25, False, 20)[1])
