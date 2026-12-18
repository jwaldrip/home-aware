"""Room inputs through Core to shared and dedicated actuators."""

from homeassistant.components.climate import DATA_COMPONENT, ClimateEntity, ClimateEntityFeature, HVACMode
from homeassistant.const import UnitOfTemperature
from homeassistant.core import State
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import METRIC_SYSTEM

from custom_components.home_aware.covers import plan_blind, plan_vent
from custom_components.home_aware.measurements import measure
from harness import CoreCase

THERMO = "climate.central"
PRESENCE = "binary_sensor.occupied"
TEMP = "sensor.air_temperature"
THERMO_ATTRS = {"temperature": 70, "current_temperature": 70, "min_temp": 60, "max_temp": 90,
                "target_temp_step": 1, "supported_features": 393, "hvac_action": "heating"}
FAN = {"supported_features": 57, "percentage_step": 100/3, "percentage": 0}


class Thermostat(ClimateEntity):
    _attr_name = "Central"
    _attr_should_poll = False
    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.COOL, HVACMode.OFF]
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE

    def __init__(self, celsius, step, mode):
        self._attr_hvac_mode = mode
        self._attr_native_temperature_unit = UnitOfTemperature.CELSIUS if celsius else UnitOfTemperature.FAHRENHEIT
        self._attr_min_temp, self._attr_max_temp = (10, 32) if celsius else (60, 90)
        self._attr_target_temperature_step = step
        self._attr_native_current_temperature = self._attr_native_target_temperature = 20 if celsius else 70
        self.commands = []

    async def async_set_temperature(self, **kwargs):
        self.commands.append(kwargs)
        self._attr_native_target_temperature = kwargs["temperature"]
        self.async_write_ha_state()


class TestComfort(CoreCase):
    async def thermostat(self, *, celsius=False, step=1, mode=HVACMode.HEAT):
        self.assertTrue(await async_setup_component(self.hass, "climate", {}))
        thermostat = Thermostat(celsius, step, mode)
        await self.hass.data[DATA_COMPONENT].async_add_entities([thermostat])
        self.assertEqual(thermostat.entity_id, THERMO)
        return thermostat

    def sample(self, eid, reading, cls="temperature", unit="°F"):
        self.set(eid, str(reading), {"device_class": cls, "unit_of_measurement": unit})

    async def test_shared_thermostat_and_manual_change(self):
        thermostat = await self.thermostat()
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
        thermostat._attr_native_target_temperature = 73
        thermostat.async_write_ha_state()
        await self.settle()
        self.assertEqual(first.zone.data["base"], 70)
        self.assertFalse(first.held("climate"))
        self.sample(TEMP, 66)
        await self.settle()
        self.assertEqual(len(self.calls), 1, "Dwell must apply to both rooms")
        thermostat._attr_native_target_temperature = 71
        thermostat.async_write_ha_state()
        await self.settle()
        self.assertTrue(all(r.held("climate") for r in rooms))
        self.assertEqual(first.zone.data["base"], 71)
        self.assertEqual(len(self.calls), 1)

    async def test_observe_only_room_can_veto_but_cannot_request(self):
        thermostat = await self.thermostat()
        self.set(PRESENCE, "on")
        self.sample(TEMP, 64)
        self.set("input_boolean.permit", "off")
        self.sample("sensor.den", 78)
        first = await self.add_room("Study", {"presence": [PRESENCE], "comfort": {
            "temperature": [TEMP], "thermostat": THERMO}})
        second = await self.add_room("Den", {"presence": [PRESENCE], "comfort": {
            "temperature": ["sensor.den"], "thermostat": THERMO, "climate_enabled": "input_boolean.permit"}})
        await self.enable(first, "climate")
        first.tick(None)
        await self.settle()
        self.assertEqual(first.decisions["climate"][1]["reason"], "conflicting_demand")
        await self.enable(second, "climate")
        self.sample("sensor.den", "unavailable")
        await self.settle()
        self.assertEqual(first.decisions["climate"][1]["reason"], "invalid_room_temperature")
        self.set("input_boolean.permit", "unavailable")
        self.sample(TEMP, 70)
        self.sample("sensor.den", 62)
        await self.settle()
        self.assertEqual(thermostat.commands, [])
        self.set("input_boolean.permit", "on")
        await self.settle()
        self.assertEqual(thermostat.commands, [{"entity_id": [THERMO], "temperature": 73}])

    async def test_core_rounding_preserves_baseline_and_external_preset_holds(self):
        thermostat = await self.thermostat(step=0.5)
        self.set(PRESENCE, "on")
        self.sample(TEMP, 65.5)
        room = await self.add_room("Office", {"presence": [PRESENCE], "comfort": {
            "temperature": [TEMP], "thermostat": THERMO}})
        await self.enable(room, "climate")
        room.tick(None)
        await self.settle()
        self.assertEqual(thermostat.commands, [{"entity_id": [THERMO], "temperature": 72.5}])
        self.assertEqual(self.hass.states.get(THERMO).attributes["temperature"], 72)
        self.assertFalse(room.held("climate"))
        self.assertEqual(room.zone.data["base"], 70)
        later = room.now() + 901
        room.now = lambda: later
        self.sample(TEMP, 60)
        await self.settle()
        self.assertEqual(thermostat.commands[-1], {"entity_id": [THERMO], "temperature": 73})
        attrs = self.hass.states.get(THERMO).attributes
        self.set(THERMO, "heat", {**attrs, "preset_mode": "away"})
        await self.settle()
        self.assertTrue(room.held("climate"))
        room.resume()
        self.record("climate", ["set_preset_mode"])
        await self.hass.services.async_call("climate", "set_preset_mode",
                                            {"entity_id": THERMO, "preset_mode": "away"}, blocking=True)
        await self.settle()
        self.assertTrue(room.held("climate"))

    async def test_native_celsius_grid_on_fahrenheit_installation(self):
        thermostat = await self.thermostat(celsius=True, step=0.5)
        self.set(PRESENCE, "on")
        self.sample(TEMP, 65)
        room = await self.add_room("Studio", {"presence": [PRESENCE], "comfort": {
            "temperature": [TEMP], "thermostat": THERMO}})
        await self.enable(room, "climate")
        room.tick(None)
        await self.settle()
        self.assertEqual(len(thermostat.commands), 1)
        self.assertAlmostEqual(thermostat.commands[0]["temperature"], 21.5)
        self.assertEqual(room.zone.data["base"], 68)
        self.assertFalse(room.held("climate"))

    async def test_missing_native_grid_never_writes(self):
        self.set(THERMO, "heat", THERMO_ATTRS)
        self.set(PRESENCE, "on")
        self.sample(TEMP, 62)
        self.record("climate", ["set_temperature"])
        room = await self.add_room("Study", {"presence": [PRESENCE], "comfort": {
            "temperature": [TEMP], "thermostat": THERMO}})
        await self.enable(room, "climate")
        room.tick(None)
        await self.settle()
        self.assertEqual(room.decisions["climate"][1]["reason"], "unknown_thermostat_grid")
        self.assertFalse(self.calls)

    async def test_off_mode_missing_input_and_permission(self):
        self.set(PRESENCE, "on")
        self.sample(TEMP, 60)
        self.set("input_boolean.allow", "off")
        await self.thermostat(mode=HVACMode.OFF)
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

    async def test_manual_off_during_purifier_outage(self):
        self.set(PRESENCE, "on")
        self.sample("sensor.particles", 45, "pm25", "µg/m³")
        self.set("fan.filter", "on", {**FAN, "percentage": 100})
        self.record("fan", ["turn_on", "set_percentage"])
        room = await self.add_room("Kitchen", {"presence": [PRESENCE], "air": {
            "pm25": ["sensor.particles"], "purifier": "fan.filter"}})
        await self.enable(room, "purifier")
        self.set("fan.filter", "unavailable")
        await self.settle()
        self.set("fan.filter", "off", FAN)
        await self.settle()
        self.assertTrue(room.held("purifier"))
        self.assertFalse(self.calls)

    async def test_measurement_stays_paired_with_unit(self):
        self.set(PRESENCE, "on")
        self.sample(TEMP, 68)
        room = await self.add_room("Office", {"presence": [PRESENCE], "comfort": {"temperature": [TEMP]}})
        eid = self.entity(room, "sensor", "temperature")
        self.hass.config.units = METRIC_SYSTEM
        self.sample(TEMP, 71.6)
        await self.settle()
        state = self.hass.states.get(eid)
        self.assertEqual(room.metrics["temperature"], 22)
        self.assertAlmostEqual(float(state.state), {"°F": 71.6, "°C": 22}[state.attributes["unit_of_measurement"]])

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
        thermostat = self.hass.states.get(THERMO)
        now = room.now()
        self.assertIsNone(plan_vent(damper, 60, (68, 74), thermostat, True, False, now)[1])
        self.assertIsNone(plan_vent(curtain, 80, (68, 74), thermostat, True, False, now)[1])
        self.assertIsNone(plan_vent(damper, 80, (68, 74), thermostat, True, None, now)[1])
        self.assertIsNone(plan_vent(damper, 80, (68, 74), thermostat, True, False, now + 3601)[1])
        for mode in ("off", "heat", "heat_cool"):
            stale_action = State(THERMO, mode, thermostat.attributes)
            self.assertIsNone(plan_vent(damper, 80, (68, 74), stale_action, True, False, now)[1])
        for kind in ("garage", "gate", "window", "door", "awning", "damper"):
            unsafe = State("cover.unsuitable", "open", {**curtain.attributes, "device_class": kind})
            self.assertIsNone(plan_blind(unsafe, 80, (68, 74), 25, False, 20)[1])
