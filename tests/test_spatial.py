"""Reviewed synthetic geometry through real room controllers and Core services."""

from datetime import datetime, timedelta, timezone

from homeassistant.components.climate import DATA_COMPONENT, HVACMode
from homeassistant.helpers import entity_registry
from homeassistant.setup import async_setup_component

from custom_components.home_aware import spatial
from harness import CoreCase
from test_air_path import AirCase, DOOR, FILTER, PARTICLES, PM
from test_comfort import FAN, PRESENCE, TEMP, THERMO, THERMO_ATTRS, Thermostat
from test_entry import LIGHT, MODES, MOTION

CONTACT = "binary_sensor.landing"
BED = "binary_sensor.bed"
OTHER = "sensor.other"
OPEN = {"device_class": "door"}
TEMPERATURE = {"device_class": "temperature", "unit_of_measurement": "°F"}
LUX = {"device_class": "illuminance", "unit_of_measurement": "lx"}
DAMPER = {"device_class": "damper", "supported_features": 4, "current_position": 25}


def link(a="a", b="b", kind="door", *, contact=CONTACT, enabled=True):
    return {"id": f"{kind}_{a}_{b}", "kind": kind, "rooms": [a, b], "enabled": enabled,
            "contact": contact if kind == "door" else None}


class AtlasCase:
    async def map_rooms(self, *rooms, links=None, **settings):
        manager = rooms[0].manager
        ids = dict(zip("abcd", rooms))
        links = [link()] if links is None else links
        layout = {"rooms": [{"id": key, "volume_m3": 20 if key == "a" else 60} for key in ids],
                  "openings": [{"id": row["id"], "normal": [1, 0, 0]} for row in links]}
        await manager.atlas.save({"model": {"layout": layout}, "membership": {k: r.area for k, r in ids.items()},
                                  "links": links, "north_deg": 0, "north_confirmed": False, "placements": [],
                                  "active": True, **settings})
        await self.settle()

    def decision(self, room, scope):
        return self.hass.states.get(self.entity(room, "sensor", scope + "_decision")).attributes


class TestSpatialAir(AtlasCase, AirCase):
    async def test_multihop_air_requires_both_contact_and_room_gates(self):
        source = await self.source(25)
        hall = await self.add_room("Landing", {"presence": [PRESENCE]})
        study = await self.member()
        self.set("sensor.upstairs", "100", PARTICLES)
        other = await self.add_room("Attic", {"presence": [PRESENCE], "air": {"pm25": ["sensor.upstairs"]},
                                            "shared_air": {"airspace": "upstairs"}})
        self.set(CONTACT, "unavailable", OPEN)
        links = [link(), link("b", "c", "stairs"), link("c", "d", "opening"),
                 link("a", "c", "opening", enabled=False), link("a", "c", "window"),
                 link("a", "outside", "opening"), link("c", "outside", "opening")]
        await self.map_rooms(source, hall, study, other, links=links)
        route = lambda: spatial.open_path(study.manager, study.area, source.area)
        self.assertEqual(route(), [])
        self.assertIsNone(study.air.pm25)
        self.assertEqual(self.decision(study, "purifier")["basis"], "isolated")
        self.set(CONTACT, "on", {**OPEN, "restored": True})
        await self.settle()
        self.assertEqual(route(), [])
        self.set(CONTACT, "on", OPEN)
        await self.settle()
        self.assertEqual(route(), [study.area, hall.area, source.area])
        self.assertEqual(study.air.pm25, 25)
        self.assertEqual(self.decision(study, "purifier")["parameters"], {"percentage": 100})
        self.assertFalse(self.calls)
        await self.enable(study, "purifier")
        await self.advance(0, study)
        self.assertEqual(self.speed(FILTER), 100)
        self.set(CONTACT, "off", OPEN)
        await self.settle()
        self.assertEqual(self.speed(FILTER), 0)
        self.set(DOOR, "off", OPEN)
        self.set(CONTACT, "on", OPEN)
        await self.settle()
        self.assertTrue(route(), "Movement is independent of the room's PM gate")
        self.assertIsNone(study.air.pm25)
        self.set(PM, "80", PARTICLES)
        await self.advance(601, study)
        self.assertEqual([c.service for c in self.calls], ["turn_on", "turn_off"])
        self.clock = self.hass.states.get(CONTACT).last_reported.timestamp() + 3601
        self.assertEqual(route(), [])

    async def test_unloading_a_gated_intermediate_cannot_start_filtration(self):
        source = await self.source(25)
        self.set(DOOR, "off", OPEN)
        hall = await self.add_room("Landing", {"presence": [PRESENCE], "shared_air": {
            "airspace": "Downstairs", "doors": [DOOR]}})
        study = await self.member(doors=())
        await self.map_rooms(source, hall, study, links=[link(kind="opening"), link("b", "c", "stairs")])
        await self.enable(study, "purifier")
        await self.hass.config_entries.async_unload(hall.entry.entry_id)
        await self.advance(0, study)
        self.assertIsNone(study.air.pm25)
        self.assertFalse(self.calls)
        await self.hass.config_entries.async_setup(hall.entry.entry_id)
        await self.settle()
        self.assertFalse(self.calls)
        self.set(DOOR, "on", OPEN)
        await self.settle()
        self.assertEqual(self.speed(), 100)

    async def test_disabled_or_missing_topology_keeps_legacy_sharing(self):
        source = await self.source(20)
        target = await self.member(doors=())
        self.assertEqual(target.air.pm25, 20)
        await self.map_rooms(source, target, links=[])
        self.assertIsNone(target.air.pm25)
        await self.map_rooms(source, target, links=[link(contact=None)])
        self.assertIsNone(target.air.pm25)
        await self.map_rooms(source, target, active=False)
        self.assertEqual(target.air.pm25, 20)
        self.assertEqual(spatial.open_path(target.manager, source.area, target.area), [])
        self.assertFalse(self.calls)

    async def test_unmapped_peer_cannot_bridge_isolated_rooms(self):
        source = await self.source(20)
        study = await self.member(doors=())
        self.set("sensor.den_pm", "50", PARTICLES)
        await self.add_room("Den", {"presence": [PRESENCE], "air": {"pm25": ["sensor.den_pm"]},
                                    "shared_air": {"airspace": "Downstairs"}})
        await self.map_rooms(source, links=[])
        self.assertEqual(source.air.pm25, 20, "The mapped source is isolated")
        self.assertEqual(study.air.pm25, 50, "Two unmapped rooms still share")
        await self.map_rooms(study, links=[])
        self.assertIsNone(study.air.pm25)
        self.assertEqual(source.air.pm25, 50)
        await self.map_rooms(source, study, links=[])
        self.assertIsNone(study.air.pm25)
        await self.map_rooms(source, study, links=[link(kind="opening")])
        self.assertEqual(study.air.pm25, 20)
        self.assertFalse(self.calls)

    async def test_mqtt_atlas_contact_requires_new_observation(self):
        contact = entity_registry.async_get(self.hass).async_get_or_create(
            "binary_sensor", "mqtt", "portal", original_device_class="door").entity_id
        self.set(contact, "on", OPEN)
        source = await self.source(25)
        study = await self.member(doors=())
        await self.map_rooms(source, study, links=[link(contact=contact)])
        self.assertIsNone(study.air.pm25)
        self.set(contact, "on", OPEN)
        await self.settle()
        self.assertEqual(study.air.pm25, 25)
        self.set(contact, "unavailable", OPEN)
        self.set(contact, "on", OPEN)
        await self.settle()
        self.assertIsNone(study.air.pm25)


class TestSpatialEquipment(AtlasCase, CoreCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.set(CONTACT, "on", OPEN)
        self.set(MOTION, "off")
        self.set(PRESENCE, "on")
        self.set(TEMP, "80", TEMPERATURE)
        self.set(OTHER, "70", TEMPERATURE)
        self.set("sun.sun", "above_horizon", {"elevation": 30, "azimuth": 270})

    async def test_neighbor_sleep_dims_only_and_manual_off_wins(self):
        self.record("light", ["turn_on", "turn_off"])
        self.set(LIGHT, "off", MODES)
        self.set(BED, "off")
        room = await self.add_room("Landing", {"presence": [MOTION], "lights": [LIGHT]})
        peer = await self.add_room("Bedroom", {"presence": [PRESENCE], "sleep": [BED]})
        await self.map_rooms(room, peer)
        await self.enable(room, "lighting")
        self.set(MOTION, "on")
        await self.settle()
        self.assertEqual([c.data["brightness_pct"] for c in self.calls], [100])
        self.set(LIGHT, "on", {**MODES, "brightness": 255, "color_temp_kelvin": 4500}, context=self.calls[0].context)
        await self.settle()
        now = room.now() + 20
        room.now = lambda: now
        self.set(BED, "on")
        await self.settle()
        self.assertEqual([c.data["brightness_pct"] for c in self.calls], [100, 10])
        self.assertEqual(self.decision(room, "lighting")["reason"], "neighbor_sleep_cap")
        self.set(LIGHT, "on", {**MODES, "brightness": 26, "color_temp_kelvin": 2200}, context=self.calls[-1].context)
        await self.settle()
        now += 20
        self.set(BED, "off")
        await self.settle()
        self.assertEqual(len(self.calls), 2)
        self.set(LIGHT, "off", MODES)
        self.set(BED, "on")
        await self.settle()
        self.set(CONTACT, "unknown", OPEN)
        await self.settle()
        room.tick(None)
        await self.settle()
        self.assertTrue(room.held("lighting"))
        self.assertEqual(len(self.calls), 2)

    async def test_unknown_door_carries_sleep_risk_but_not_daylight(self):
        self.set(LIGHT, "off", MODES)
        self.set("sensor.lux", "120", LUX)
        self.set(BED, "unknown")
        room = await self.add_room("Hall", {"presence": [MOTION], "lights": [LIGHT]})
        peer = await self.add_room("Den", {"presence": [PRESENCE], "sleep": [BED], "illuminance": ["sensor.lux"]})
        await self.map_rooms(room, peer)
        self.set(MOTION, "on")
        await self.settle()
        self.assertEqual(self.decision(room, "lighting")["reason"], "neighbor_daylight")
        for contact, expected in (("unknown", 10), ("off", 100), ("on", 10)):
            self.set(MOTION, "off")
            await self.settle()
            room.vacancy_cancel()
            room.vacated(None)
            self.set(CONTACT, contact, OPEN)
            self.set("sensor.lux", "500", {**LUX, "restored": contact == "on"})
            self.set(MOTION, "on")
            await self.settle()
            self.assertEqual(self.decision(room, "lighting")["parameters"]["brightness_pct"], expected)
        self.assertFalse(self.calls)

    async def test_restored_off_does_not_clear_a_neighbors_sleep_guard(self):
        self.set(LIGHT, "off", MODES)
        self.set(BED, "off", {"restored": True})
        room = await self.add_room("Landing", {"presence": [MOTION], "lights": [LIGHT]})
        peer = await self.add_room("Bedroom", {"presence": [PRESENCE], "sleep": [BED]})
        await self.map_rooms(room, peer)
        self.set(MOTION, "on")
        await self.settle()
        self.assertIsNone(peer.comfort_sleep())
        self.assertEqual(self.decision(room, "lighting")["parameters"]["brightness_pct"], 10)
        self.assertFalse(self.calls)

    async def test_bedtime_tick_can_only_dim_lit_bulbs(self):
        self.record("light", ["turn_on", "turn_off"])
        dim = "light.dim"
        self.set(LIGHT, "on", {**MODES, "brightness": 200})
        self.set(dim, "on", {**MODES, "brightness": 5})
        room = await self.add_room("Passage", {"presence": [PRESENCE], "lights": [LIGHT, dim]})
        peer = await self.add_room("Bedroom", {"presence": [PRESENCE],
                                               "night": {"bedtime": "21:00", "night_end": "07:00"}})
        evening = (datetime.now(timezone.utc) + timedelta(days=1)).replace(hour=20, minute=59, second=0)
        clock = evening.timestamp()
        room.now = peer.now = lambda: clock
        room.next_adjust = clock + 300
        await self.map_rooms(room, peer, links=[link(kind="opening")])
        await self.enable(room, "lighting")
        clock += 60
        room.tick(None)
        await self.settle()
        self.assertEqual([(list(c.data["entity_id"]), c.data["brightness_pct"]) for c in self.calls],
                         [([LIGHT], 10)])

    async def test_circulation_uses_live_peer_and_preserves_dwell_and_hold(self):
        self.set("fan.ceiling", "off", FAN)
        self.record("fan", ["turn_on", "turn_off", "set_percentage"])
        room = await self.add_room("Study", {"presence": [MOTION], "comfort": {
            "temperature": [TEMP], "fan": "fan.ceiling"}})
        peer = await self.add_room("Hall", {"presence": [PRESENCE], "comfort": {"temperature": [OTHER]}})
        await self.map_rooms(room, peer)
        self.assertEqual(self.decision(room, "fan")["reason"], "already_off")
        self.set(MOTION, "on")
        await self.settle()
        self.assertEqual(self.decision(room, "fan")["parameters"], {"percentage": 66})
        self.set(OTHER, "80", TEMPERATURE)
        await self.settle()
        self.assertEqual(self.decision(room, "fan")["parameters"], {"percentage": 100})
        self.set(OTHER, "65", {**TEMPERATURE, "restored": True})
        await self.settle()
        self.assertEqual(self.decision(room, "fan")["parameters"], {"percentage": 100})
        self.assertFalse(self.calls)
        await self.enable(room, "fan")
        self.set(MOTION, "off")
        self.set(CONTACT, "off", OPEN)
        await self.settle()
        self.assertTrue(room.vacancy_cancel)
        self.assertFalse(self.calls, "A contact change cannot start a fan during the vacancy delay")
        await self.map_rooms(room, peer, active=False)
        self.assertFalse(self.calls, "Removing the topology cannot manufacture live presence")
        await self.map_rooms(room, peer)
        self.set(MOTION, "on")
        self.set(CONTACT, "on", OPEN)
        self.set(OTHER, "65", TEMPERATURE)
        await self.settle()
        self.assertEqual([c.data["percentage"] for c in self.calls], [66])
        self.set("fan.ceiling", "on", {**FAN, "percentage": 66}, context=self.calls[0].context)
        self.set(CONTACT, "off", OPEN)
        await self.settle()
        self.assertEqual(room.decisions["fan"][0], "waiting")
        self.assertEqual(self.decision(room, "fan")["parameters"], {"percentage": 100})
        self.set("fan.ceiling", "off", FAN)
        await self.settle()
        await self.hass.config_entries.async_unload(peer.entry.entry_id)
        self.set(CONTACT, "on", OPEN)
        await self.settle()
        self.assertTrue(room.held("fan"))
        self.assertEqual(len(self.calls), 1)

    async def test_connected_fan_can_step_up_from_preset_only_feedback(self):
        self.set("fan.ceiling", "on", {**FAN, "percentage": None, "preset_mode": "low"})
        self.record("fan", ["set_percentage"])
        room = await self.add_room("Study", {"presence": [PRESENCE], "comfort": {
            "temperature": [TEMP], "fan": "fan.ceiling"}})
        peer = await self.add_room("Hall", {"presence": [PRESENCE], "comfort": {"temperature": [OTHER]}})
        await self.map_rooms(room, peer)
        self.assertEqual(self.decision(room, "fan")["parameters"], {"percentage": 66})
        await self.enable(room, "fan")
        room.tick(None)
        await self.settle()
        self.assertEqual([c.data["percentage"] for c in self.calls], [66])
        self.set("fan.ceiling", "on", {**FAN, "percentage": None, "preset_mode": "medium"},
                 context=self.calls[0].context)
        await self.settle()
        self.assertFalse(room.held("fan"))

    async def test_vent_priority_increases_flow_without_ever_closing(self):
        self.record("cover", ["set_cover_position", "close_cover"])
        self.set(THERMO, "cool", {**THERMO_ATTRS, "hvac_action": "cooling"})
        self.set("cover.supply", "open", DAMPER)
        self.set("cover.peer", "open", {**DAMPER, "current_position": 100})
        room, peer = [await self.add_room(name, {"presence": [PRESENCE], "comfort": {
            "temperature": [temp], "thermostat": THERMO}, "covers": {"vent": vent}})
            for name, temp, vent in (("Loft", TEMP, "cover.supply"), ("Hall", OTHER, "cover.peer"))]
        await self.map_rooms(room, peer)
        self.assertEqual(self.decision(room, "vent")["parameters"], {"position": 75})
        self.set(CONTACT, "off", OPEN)
        await self.settle()
        self.assertEqual(self.decision(room, "vent")["parameters"], {"position": 100})
        self.assertFalse(self.calls)
        await self.enable(room, "vent")
        self.set(CONTACT, "on", OPEN)
        await self.settle()
        self.assertEqual([(c.service, c.data["position"]) for c in self.calls], [("set_cover_position", 75)])
        self.set("cover.supply", "open", {**DAMPER, "current_position": 75}, context=self.calls[0].context)
        await self.settle()
        self.assertEqual(self.decision(room, "vent")["reason"], "shared_supply")
        self.assertNotIn("parameters", self.decision(room, "vent"))
        self.set("cover.peer", "open", DAMPER)
        await self.settle()
        self.assertEqual(room.decisions["vent"][0], "waiting")
        self.assertEqual(self.decision(room, "vent")["parameters"], {"position": 100})
        self.assertEqual(len(self.calls), 1)

    async def test_shade_requires_confirmed_binding_north_and_facing_sun(self):
        self.record("cover", ["set_cover_position"])
        self.set("cover.shade", "open", {**DAMPER, "device_class": "shade", "current_position": 100})
        room = await self.add_room("Library", {"presence": [PRESENCE], "comfort": {"temperature": [TEMP]},
                                               "covers": {"blind": "cover.shade"}})
        window = link("a", "outside", "window")
        binding = {"entity_id": "cover.shade", "room": "a", "anchor": window["id"], "status": "proposed"}
        await self.map_rooms(room, links=[window], placements=[binding], north_confirmed=True)
        self.assertEqual(self.decision(room, "blind")["reason"], "reduce_solar_gain")
        binding = {**binding, "status": "confirmed"}
        await self.map_rooms(room, links=[window], placements=[binding])
        self.assertEqual(self.decision(room, "blind")["reason"], "reduce_solar_gain")
        await self.map_rooms(room, links=[window], placements=[binding], north_deg=30, north_confirmed=True)
        self.assertEqual(self.decision(room, "blind")["reason"], "window_not_sunlit")
        self.assertFalse(self.calls)
        await self.enable(room, "blind")
        self.set("sun.sun", "above_horizon", {"elevation": 40})
        await self.settle()
        self.assertEqual(self.decision(room, "blind")["reason"], "missing_solar_angles")
        self.set("sun.sun", "above_horizon", {"elevation": 40, "azimuth": 200})
        await self.settle()
        self.assertEqual([c.data["position"] for c in self.calls], [20])

    async def climate_rooms(self, *, named=False, mode=HVACMode.HEAT):
        self.assertTrue(await async_setup_component(self.hass, "climate", {}))
        plant = Thermostat(False, 1, mode)
        await self.hass.data[DATA_COMPONENT].async_add_entities([plant])
        self.set(TEMP, "64" if mode == HVACMode.HEAT else "78", TEMPERATURE)
        climate = {} if named else {"thermostat": THERMO}
        first, second = [await self.add_room(name, {"presence": [PRESENCE], "comfort": {
            "temperature": [eid], **climate}}) for name, eid in (("Nook", TEMP), ("Studio", OTHER))]
        await self.map_rooms(first, second)
        return first, second, plant

    async def test_shared_thermostat_keeps_individual_guards_and_permissions(self):
        room, peer, plant = await self.climate_rooms()
        self.assertEqual(self.decision(room, "climate")["parameters"], {"temperature": 71})
        self.assertEqual(self.decision(room, "climate")["reason"], "volume_weighted_heat")
        self.set(CONTACT, "unavailable", OPEN)
        await self.settle()
        self.assertEqual(self.decision(room, "climate")["parameters"], {"temperature": 73})
        self.set(CONTACT, "on", OPEN)
        self.set(OTHER, "75", TEMPERATURE)
        await self.settle()
        self.assertEqual(self.decision(room, "climate")["reason"], "conflicting_demand")
        self.set(OTHER, "unavailable", TEMPERATURE)
        await self.settle()
        self.assertEqual(self.decision(room, "climate")["reason"], "invalid_room_temperature")
        self.assertFalse(plant.commands)
        await self.enable(room, "climate")
        self.set(OTHER, "70", TEMPERATURE)
        await self.settle()
        self.assertEqual([c["temperature"] for c in plant.commands], [73], "Observe-only rooms cannot dilute a request")
        self.assertEqual(peer.decisions["climate"][0], "excluded")

    async def test_isolated_cooling_request_is_not_diluted_by_connected_rooms(self):
        room, peer, plant = await self.climate_rooms(mode=HVACMode.COOL)
        self.assertEqual(self.decision(room, "climate")["reason"], "volume_weighted_cool")
        self.assertEqual(self.decision(room, "climate")["parameters"], {"temperature": 69})
        self.set("sensor.attic", "76", TEMPERATURE)
        attic = await self.add_room("Attic", {"presence": [PRESENCE], "comfort": {
            "temperature": ["sensor.attic"], "thermostat": THERMO}})
        await self.map_rooms(room, peer, attic)
        self.assertEqual(self.decision(room, "climate")["parameters"], {"temperature": 68})
        self.set(OTHER, "69", TEMPERATURE)
        await self.settle()
        self.assertEqual(self.decision(room, "climate")["parameters"], {"temperature": 69})
        self.assertFalse(plant.commands)

    async def test_named_zone_weights_only_outside_priority_and_rechecks_dispatch(self):
        room, peer, plant = await self.climate_rooms(named=True)
        zone = await self.add_zone("Level", THERMO, [room, peer], room, strategy="gentle",
                                   window="scheduled", start="02:00", end="03:00")
        day = datetime.now(timezone.utc) - timedelta(days=1)
        zone.now = lambda: day.replace(hour=2).timestamp()
        zone.tick(None)
        await self.settle()
        self.assertEqual(self.decision(zone, "hvac_zone")["parameters"], {"temperature": 73})
        zone.now = lambda: day.replace(hour=12).timestamp()
        zone.tick(None)
        await self.settle()
        self.assertEqual(self.decision(zone, "hvac_zone")["parameters"], {"temperature": 71})
        self.set(OTHER, "80", TEMPERATURE)
        await self.settle()
        self.assertNotIn("parameters", self.decision(zone, "hvac_zone"))
        self.set(OTHER, "70", TEMPERATURE)
        await self.settle()
        self.assertFalse(plant.commands)
        await self.enable(zone, "hvac_zone")
        self.assertEqual([c["temperature"] for c in plant.commands], [71])
        self.set(CONTACT, "off", OPEN)
        await self.settle()
        self.assertEqual(zone.decisions["hvac_zone"][0], "waiting")
        self.assertEqual([c["temperature"] for c in plant.commands], [71])
