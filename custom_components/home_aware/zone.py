"""One setpoint owner and one persistent baseline per physical thermostat."""

from homeassistant.components.climate import DATA_COMPONENT
from homeassistant.config_entries import ConfigEntryChange, SIGNAL_CONFIG_ENTRY_CHANGED
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.storage import Store
from homeassistant.helpers.temperature import display_temp

from . import spatial
from .actuator import Recovery
from .climate_policy import Demand, plan_climate
from .common import valid, value
from .const import DOMAIN, HVAC_ZONE
from .measurements import convert, read_band

CLIMATE = "climate"


class Zones:
    def __init__(self, hass):
        self.hass = hass
        self.store = Store(hass, 1, f"{DOMAIN}.thermostats", atomic_writes=True)
        self.zones = {}
        self.controllers = {}
        self.rooms = {}
        self.recoveries = {}

    async def load(self):
        self.data = await self.store.async_load() or {}
        self.sync_claims()
        for eid, data in self.data.items():
            if data.get("recovery"):
                self.watch_recovery(eid)
        async_dispatcher_connect(self.hass, SIGNAL_CONFIG_ENTRY_CHANGED, self.entry_changed)

    def watch_recovery(self, eid):
        if eid not in self.recoveries:
            self.recoveries[eid] = Recovery(self, eid)

    @callback
    def entry_changed(self, change, entry):
        if entry.domain != DOMAIN or change == ConfigEntryChange.UPDATED:
            return
        if entry.data.get("kind") == HVAC_ZONE:
            self.sync_claims()
        else:
            self.notify(entry.entry_id)

    def sync_claims(self):
        # A disabled or failed zone still owns its thermostat. A room that
        # missed the handoff while unloaded cannot inherit the old permission.
        owners = {entry.data["thermostat"]: entry.entry_id
                  for entry in self.hass.config_entries.async_entries(DOMAIN)
                  if entry.data.get("kind") == HVAC_ZONE}
        for eid in self.data.keys() | owners.keys():
            data = self.data.setdefault(eid, {})
            if data.get("owner") == owners.get(eid):
                continue
            data["owner"] = owners.get(eid)
            data["epoch"] = data.get("epoch", 0) + 1
            if data["owner"] and "base" in data:
                data["handoff"] = {"target": data["base"], "unit": data["unit"],
                                   "states": [[data["mode"], temp, data.get("preset")]
                                              for temp in (data.get("observed"), data.get("expected"),
                                                           data.get("display")) if temp is not None]}
            elif not data["owner"]:
                data.pop("handoff", None)
            for key in ("base", "expected", "observed", "display"):
                data.pop(key, None)
            if zone := self.zones.get(eid):
                for room in zone.rooms:
                    room.check_owner()
            self.save()

    def claimed(self, eid):
        data = self.data.get(eid, {})
        return bool(data.get("owner") or data.get("fault"))

    def notify(self, room_id):
        for controller in self.controllers.values():
            if room_id in controller.members:
                controller.schedule()

    def share_changed(self, room):
        """Notify peers only on source changes, never in response to a recomputation."""
        if room.air_key:
            for peer in self.rooms.values():
                if peer is not room and not peer.closed and room.air_key == peer.air_key:
                    peer.schedule_environment()

    def register(self, room):
        self.rooms[room.entry.entry_id] = room
        self.notify(room.entry.entry_id)
        self.share_changed(room)

    def attach(self, room, eid):
        if eid not in self.zones:
            self.zones[eid] = Zone(self, eid)
        zone = self.zones[eid]
        zone.rooms.append(room)
        return zone

    def detach(self, room):
        self.rooms.pop(room.entry.entry_id, None)
        self.notify(room.entry.entry_id)
        self.share_changed(room)
        if zone := room.zone:
            zone.rooms.remove(room)
            if not zone.rooms:
                del self.zones[zone.eid]

    def save(self):
        self.store.async_delay_save(lambda: self.data, 1)


class Zone:
    def __init__(self, owner, eid):
        self.owner = owner
        self.eid = eid
        self.rooms = []
        self.data = owner.data.setdefault(eid, {})
        self.pending = None
        self.own_context = None

    def schedule(self):
        if not self.pending and self.rooms:
            self.pending = self.rooms[0].hass.loop.call_soon(self.evaluate)

    def override(self, source):
        if self.owner.claimed(self.eid):
            return
        self.data.pop("expected", None)
        if source not in ("service_failed", "unconfirmed_setpoint"):
            self.data.pop("base", None)
        self.owner.save()
        for room in self.rooms:
            room.pause(CLIMATE, source)

    def acknowledge(self, state, target):
        d = self.data
        if ("expected" not in d or state.state != d["mode"] or target is None
                or target not in (d["expected"], d["display"])):
            return False
        d["observed"] = target
        d["preset"] = state.attributes.get("preset_mode")
        del d["expected"]
        self.owner.save()
        return True

    def observe(self, old, new):
        if self.owner.claimed(self.eid) or not valid(old) or not valid(new):
            return
        target = value(new.attributes.get("temperature"))
        preset_changed = new.attributes.get("preset_mode") != old.attributes.get("preset_mode")
        if new.state == old.state and target == value(old.attributes.get("temperature")) and not preset_changed:
            return
        if not self.acknowledge(new, target):
            self.override(self.eid)

    @staticmethod
    def demand(room, requesting):
        cfg, hass = room.cfg, room.hass
        low, high = read_band(hass, cfg, False)
        sleep_low, sleep_high = read_band(hass, cfg, True)
        return Demand(room.area, room.metrics.get("temperature"), low, high, room.occupied,
                      room.comfort_sleep(), sleep_low, sleep_high, requesting)

    @callback
    def evaluate(self):
        self.pending = None
        rooms = [r for r in self.rooms if not r.closed]
        if not rooms:
            return
        first = rooms[0]
        hass, now = first.hass, first.now()
        state = hass.states.get(self.eid)
        active = [r for r in rooms if r.active.get(CLIMATE)]
        def explain(reason):
            for room in rooms:
                if not room.held(CLIMATE):
                    room.report(CLIMATE, "blocked", reason=reason)

        if self.owner.claimed(self.eid):
            explain("zone_owned")
            return
        if not valid(state) or state.state not in ("heat", "cool"):
            explain("unsupported_or_off")
            return
        current = value(state.attributes.get("temperature"))
        if current is None or now - state.last_reported.timestamp() > 3600:
            explain("missing_or_stale_thermostat")
            return
        d = self.data
        unit = str(hass.config.units.temperature_unit)
        component = hass.data.get(DATA_COMPONENT)
        entity = component.get_entity(self.eid) if component else None
        if entity is None or entity.native_temperature_unit not in ("°C", "°F"):
            explain("unknown_thermostat_grid")
            return
        native = entity.native_temperature_unit
        actual = convert(value(entity.native_target_temperature), native, unit)
        if actual is None or display_temp(hass, actual, unit, entity.precision) != current:
            explain("inconsistent_thermostat")
            return
        if "expected" in d and not self.acknowledge(state, current):
            if now - d["last"] < 180:
                explain("awaiting_thermostat")
                return
            self.override("unconfirmed_setpoint")
            return
        preset = state.attributes.get("preset_mode")
        if "base" in d and (d["mode"] != state.state or d["unit"] != unit
                            or d["observed"] != current or d["preset"] != preset):
            self.override("setpoint_changed")
            return
        if "base" not in d:
            d.update(base=actual, observed=current, mode=state.state, unit=unit, preset=preset)
            self.owner.save()
        enabled = [r for r in active if not r.cfg.get("climate_enabled")
                   or hass.states.is_state(r.cfg["climate_enabled"], "on")]
        if active and not enabled:
            explain("disabled_by_helper")
            return
        if any(r.held(CLIMATE) for r in rooms):
            explain("shared_thermostat_held")
            return
        if any(CLIMATE in r.jobs for r in rooms):
            return
        chosen = enabled or rooms
        for room in rooms:
            room.read_metrics()
        demands = [self.demand(room, room in chosen) for room in rooms]
        reason, plan = plan_climate(state, demands, d["base"], unit,
                                    native_grid=(native, entity.min_temp, entity.max_temp),
                                    mixing=spatial.mixing_groups(self.owner, demands, now))
        if plan and display_temp(hass, plan.data["temperature"], unit, entity.precision) == current:
            reason, plan = "steady", None
        detail = {"reason": reason, "baseline": d["base"], "rooms": [r.area for r in rooms]}
        if plan:
            detail["parameters"] = plan.data
        writes = [t for t in d.get("writes", []) if now - t < 86400]
        waiting = now - d.get("last", 0) < 900 or len(writes) >= 24
        for room in rooms:
            if room.held(CLIMATE):
                continue
            if room not in chosen:
                room.report(CLIMATE, "excluded", reason="not_participating")
            elif not plan:
                room.report(CLIMATE, "idle", **detail)
            else:
                room.report(CLIMATE, "waiting" if waiting else "would_set_temperature", **detail)
        if not plan or not enabled or waiting:
            return
        writer = enabled[0]
        target = plan.data["temperature"]
        d.update(expected=target, display=display_temp(hass, target, unit, entity.precision),
                 last=now, writes=[*writes, now])
        self.owner.save()
        writer.submit(CLIMATE, plan, reason)
