"""Named zones from the native configuration menu to simulated hardware."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import patch

from homeassistant.components.climate import DATA_COMPONENT, ClimateEntityFeature, HVACMode
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from harness import CoreCase
from test_comfort import Thermostat, THERMO

FIRST = "sensor.studio_air"
SECOND = "sensor.hall_air"
SCOPE = "hvac_zone"


class Plant(Thermostat):
    """Expose a single setpoint only after the new mode is visible."""

    def __init__(self, mode):
        super().__init__(False, 1, mode)
        self.fail_off = self.fail_target = self.ignore_mode = False
        self.gate = None
        self.on_mode = None
        self.apply_mode(mode)

    def apply_mode(self, mode):
        self._attr_hvac_mode = HVACMode(mode)
        self._attr_supported_features = ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
        if mode != "off":
            self._attr_supported_features |= ClimateEntityFeature.TARGET_TEMPERATURE

    async def async_set_hvac_mode(self, hvac_mode):
        self.commands.append(("mode", str(hvac_mode)))
        if hvac_mode == "off" and self.fail_off:
            raise HomeAssistantError("failed to stop")
        if self.ignore_mode and hvac_mode != "off":
            return
        self.apply_mode(hvac_mode)
        self.async_write_ha_state()
        if self.on_mode:
            self.on_mode(hvac_mode)
        if self.gate and hvac_mode != "off":
            self.gate.set()
            await asyncio.Event().wait()

    async def async_set_temperature(self, **kwargs):
        if self.hvac_mode not in ("heat", "cool"):
            raise AssertionError("target written in an invalid mode")
        self.commands.append(("target", kwargs["temperature"]))
        if self.fail_target:
            raise HomeAssistantError("failed to set target")
        self._attr_native_target_temperature = kwargs["temperature"]
        self.async_write_ha_state()


class TestHvacZone(CoreCase):
    def sample(self, eid, reading):
        self.set(eid, str(reading), {"device_class": "temperature", "unit_of_measurement": "°F"})

    async def setup_zone(self, *, mode=HVACMode.OFF, strategy="forced", bind=False, arm_old=False,
                         scheduled=False, priority_temp=69, other_temp=71, vent=False):
        self.assertTrue(await async_setup_component(self.hass, "climate", {}))
        self.plant = Plant(mode)
        await self.hass.data[DATA_COMPONENT].async_add_entities([self.plant])
        self.assertEqual(self.plant.entity_id, THERMO)
        self.set("binary_sensor.activity", "off")
        self.sample(FIRST, priority_temp)
        self.sample(SECOND, other_temp)
        opts = {"presence": ["binary_sensor.activity"]}
        if vent:
            self.set("cover.register", "open", {"device_class": "damper", "current_position": 35,
                                                  "supported_features": 4})
            self.record("cover", ["set_cover_position", "close_cover"])
            opts["covers"] = {"vent": "cover.register"}
        comfort = {"temperature": [FIRST], "low": 70, "high": 72}
        if bind or vent:
            comfort["thermostat"] = THERMO
        self.first = await self.add_room("Studio", {**opts, "comfort": comfort})
        self.second = await self.add_room("Hall", {"presence": ["binary_sensor.activity"],
                                                   "comfort": {"temperature": [SECOND]}})
        if arm_old:
            await self.enable(self.first, "climate")
        zone = self.zone = await self.add_zone("North", THERMO, [self.first, self.second], self.first,
                                               strategy=strategy, window="scheduled" if scheduled else "all_day")
        self.clock = zone.now()
        zone.now = self.first.now = self.second.now = lambda: self.clock
        return zone

    async def advance(self, seconds):
        self.clock += seconds
        self.zone.tick(None)
        await self.settle()

    async def start_heat(self):
        await self.enable(self.zone, SCOPE)
        await self.advance(179)
        self.assertFalse(self.plant.commands)
        await self.advance(1)
        self.assertEqual(self.plant.commands, [("mode", "heat"), ("target", 78)])

    async def test_preview_then_confirmed_heat_and_safety_stop(self):
        zone = await self.setup_zone()
        await self.advance(181)
        decision = self.hass.states.get(self.entity(zone, "sensor", "hvac_zone_decision"))
        self.assertEqual(decision.state, "would_heat", zone.decisions)
        self.assertEqual(decision.attributes["calls"], [
            {"service": "climate.set_hvac_mode", "hvac_mode": "heat"},
            {"service": "climate.set_temperature", "temperature": 78}])
        self.assertEqual(decision.attributes["rooms"], ["Studio", "Hall"])
        self.assertFalse(zone.enabled)
        await self.start_heat()
        self.sample(FIRST, 71)
        await self.settle()
        self.assertEqual(len(self.plant.commands), 2)
        self.sample(SECOND, 80)
        await self.settle()
        self.assertEqual(self.plant.commands[-1], ("mode", "off"))
        self.assertFalse(self.second.occupied)
        self.assertTrue(zone.enabled)
        print("zone_preview=0 heat=78 safety_stop=off")

    async def test_cooling_to_opposite_edge_and_minimum_rest(self):
        zone = await self.setup_zone(priority_temp=75)
        await self.enable(zone, SCOPE)
        await self.advance(180)
        self.assertEqual(self.plant.commands, [("mode", "cool"), ("target", 65)])
        self.sample(FIRST, 70)
        await self.settle()
        self.assertEqual(len(self.plant.commands), 2)
        self.sample(FIRST, 69)
        await self.settle()
        self.assertEqual(self.plant.commands[-1], ("mode", "off"))
        await self.advance(599)
        self.assertEqual(len(self.plant.commands), 3)
        await self.advance(1)
        self.assertEqual(self.plant.commands[-2:], [("mode", "heat"), ("target", 78)])

    async def test_competing_writer_suspends_and_never_restores_over_user(self):
        zone = await self.setup_zone()
        await self.start_heat()
        await self.hass.services.async_call("climate", "set_temperature", {"entity_id": THERMO, "temperature": 71},
                                            blocking=True)
        await self.settle()
        self.assertEqual(zone.decisions[SCOPE][0], "held")
        await zone.enable(SCOPE, False)
        await self.settle()
        self.assertEqual(self.plant.commands, [("mode", "heat"), ("target", 78), ("target", 71)])

    async def test_scene_during_mode_change_blocks_target(self):
        zone = await self.setup_zone()
        self.plant.gate = asyncio.Event()
        self.record("scene", ["apply"])
        await self.enable(zone, SCOPE)
        self.clock += 181
        zone.tick(None)
        await asyncio.wait_for(self.plant.gate.wait(), 2)
        await self.hass.services.async_call("scene", "apply", {"entities": {THERMO: "heat"}}, blocking=True)
        await self.settle()
        self.assertEqual(zone.decisions[SCOPE][0], "held")
        self.assertEqual(self.plant.commands, [("mode", "heat")])

    async def test_partial_failure_falls_back_to_off_and_locks_on_failed_off(self):
        zone = await self.setup_zone()
        self.plant.fail_target = self.plant.fail_off = True
        await self.enable(zone, SCOPE)
        await self.advance(181)
        self.assertFalse(zone.enabled)
        self.assertEqual(self.plant.commands, [("mode", "heat"), ("target", 78), ("mode", "off")])
        self.assertIsNotNone(ir.async_get(self.hass).async_get_issue("home_aware", f"zone_{THERMO}"))
        with self.assertRaises(HomeAssistantError):
            await zone.enable(SCOPE, True)
        self.plant.fail_off = False
        await self.advance(181)
        self.assertTrue(self.hass.states.is_state(THERMO, "off"))
        self.assertIsNone(ir.async_get(self.hass).async_get_issue("home_aware", f"zone_{THERMO}"))

    async def test_unacknowledged_mode_never_writes_target(self):
        zone = await self.setup_zone()
        self.plant.ignore_mode = True
        await self.enable(zone, SCOPE)
        with patch("custom_components.home_aware.actuator.ACK_SECONDS", 0.01):
            await self.advance(181)
        self.assertEqual(self.plant.commands, [("mode", "heat"), ("mode", "off")])
        self.assertFalse(zone.enabled)

    async def test_lost_demand_after_mode_prevents_forced_target(self):
        zone = await self.setup_zone()
        self.plant.on_mode = lambda mode: self.sample(FIRST, 71) if mode == "heat" else None
        await self.enable(zone, SCOPE)
        await self.advance(181)
        self.assertEqual(self.plant.commands, [("mode", "heat"), ("mode", "off")])
        self.assertFalse(zone.enabled)

    async def test_missing_input_during_run_releases_control(self):
        await self.setup_zone()
        await self.start_heat()
        self.sample(SECOND, "unavailable")
        await self.settle()
        self.assertEqual(self.plant.commands[-1], ("mode", "off"))
        self.assertEqual(self.zone.decisions[SCOPE][1]["reason"], "invalid_room_temperature")
        self.sample(SECOND, 70)
        await self.settle()
        await self.advance(200)
        self.assertEqual(len(self.plant.commands), 3)

    async def test_gentle_does_not_leave_offset_after_hard_limit(self):
        zone = await self.setup_zone(mode=HVACMode.HEAT, strategy="gentle", priority_temp=65)
        await self.enable(zone, SCOPE)
        self.assertEqual(self.plant.commands, [("target", 73)])
        self.sample(SECOND, 80)
        await self.settle()
        self.assertEqual(self.plant.commands, [("target", 73), ("target", 70)])

    async def test_gentle_failure_never_uses_a_mode_command(self):
        zone = await self.setup_zone(mode=HVACMode.HEAT, strategy="gentle")
        self.plant.fail_target = True
        await zone.enable(SCOPE, True)
        await self.settle()
        self.assertFalse(zone.enabled)
        self.assertEqual(self.plant.commands, [("target", 71)])

    async def test_schedule_release_at_window_end_restores_previous_setpoint(self):
        zone = await self.setup_zone(mode=HVACMode.HEAT, scheduled=True)
        with patch("custom_components.home_aware.hvac_zone.local_time") as local:
            local.return_value = datetime(2026, 3, 1, 22, 0, tzinfo=timezone.utc)
            await self.enable(zone, SCOPE)
            await self.advance(181)
            self.assertEqual(self.plant.commands, [("target", 78)])
            self.sample(FIRST, 73)
            await self.settle()
            self.assertEqual(self.plant.commands[-1], ("mode", "off"))
            local.return_value = datetime(2026, 3, 2, 8, 0, tzinfo=timezone.utc)
            await self.advance(30)
            await self.advance(30)
            self.assertEqual(self.plant.commands[2:], [("mode", "heat"), ("target", 70)])

    async def test_claim_prevents_reactivating_old_climate(self):
        zone = await self.setup_zone(mode=HVACMode.HEAT, bind=True, arm_old=True)
        self.assertFalse(self.first.active["climate"])
        with self.assertRaises(HomeAssistantError):
            await self.first.enable("climate", True)
        self.set("binary_sensor.activity", "on")
        await self.settle()
        self.assertEqual(self.first.decisions["climate"][1]["reason"], "zone_owned")
        self.assertFalse(self.plant.commands)
        await self.hass.config_entries.async_remove(zone.entry.entry_id)
        await self.settle()
        self.assertFalse(self.first.active["climate"])
        self.assertFalse(self.plant.commands)
        await self.first.enable("climate", True)

    async def test_gentle_priority_never_changes_modes_or_ignores_missing_room(self):
        zone = await self.setup_zone(mode=HVACMode.HEAT, strategy="gentle", priority_temp=64)
        self.sample(SECOND, "unavailable")
        await self.enable(zone, SCOPE)
        self.assertFalse(self.plant.commands)
        self.sample(SECOND, 73)
        await self.settle()
        self.assertEqual(self.plant.commands, [("target", 73)])
        await zone.enable(SCOPE, False)
        await self.settle()
        self.assertEqual(self.plant.commands, [("target", 73), ("target", 70)])

    async def test_priority_vent_requires_matching_plant_and_permission(self):
        zone = await self.setup_zone(vent=True)
        await self.start_heat()
        self.plant._attr_hvac_action = "heating"
        self.plant.async_write_ha_state()
        await self.settle()
        self.assertFalse(self.calls)
        await self.enable(self.first, "vent")
        self.first.tick(None)
        await self.settle()
        self.assertEqual([(c.service, c.data["position"]) for c in self.calls], [("set_cover_position", 100)])
        await self.hass.config_entries.async_reload(zone.entry.entry_id)
        await self.settle()
        self.assertFalse(zone.entry.runtime_data.enabled)
        self.assertEqual(self.plant.commands[-1], ("mode", "off"))
