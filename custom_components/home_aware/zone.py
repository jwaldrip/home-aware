"""One setpoint owner and one persistent baseline per physical thermostat."""

from homeassistant.core import callback
from homeassistant.helpers.storage import Store

from .climate_policy import Demand, plan_climate
from .common import valid, value
from .const import DOMAIN
from .measurements import read_band

CLIMATE = "climate"


class Zones:
    def __init__(self, hass):
        self.store = Store(hass, 1, f"{DOMAIN}.thermostats", atomic_writes=True)
        self.zones = {}

    async def load(self):
        self.data = await self.store.async_load() or {}

    def attach(self, room, eid):
        if eid not in self.zones:
            self.zones[eid] = Zone(self, eid)
        zone = self.zones[eid]
        zone.rooms.append(room)
        return zone

    def detach(self, room):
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
        self.data.pop("expected", None)
        self.data.pop("base", None)
        self.owner.save()
        for room in self.rooms:
            room.pause(CLIMATE, source)

    def observe(self, old, new):
        if not valid(old) or not valid(new):
            return
        target = value(new.attributes.get("temperature"))
        if new.state == old.state and target == value(old.attributes.get("temperature")):
            return
        if (new.state == self.data.get("mode") and target is not None
                and target == self.data.get("expected")):
            self.data["observed"] = target
            self.data.pop("expected", None)
            self.owner.save()
        else:
            self.override(self.eid)

    @staticmethod
    def demand(room):
        cfg, hass = room.cfg, room.hass
        low, high = read_band(hass, cfg, False)
        sleep_low, sleep_high = read_band(hass, cfg, True)
        return Demand(room.area, room.metrics.get("temperature"), low, high, room.occupied,
                      room.signal("sleep"), sleep_low, sleep_high)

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

        if not valid(state) or state.state not in ("heat", "cool"):
            explain("unsupported_or_off")
            return
        current = value(state.attributes.get("temperature"))
        if current is None or now - state.last_reported.timestamp() > 3600:
            explain("missing_or_stale_thermostat")
            return
        d = self.data
        unit = str(hass.config.units.temperature_unit)
        if d.get("expected") is not None:
            if state.state == d["mode"] and current == d["expected"]:
                d["observed"] = d.pop("expected")
                self.owner.save()
            elif now - d["last"] < 180:
                explain("awaiting_thermostat")
                return
            else:
                self.override("unconfirmed_setpoint")
                return
        if "base" in d and (d["mode"] != state.state or d["unit"] != unit or d["observed"] != current):
            self.override("setpoint_changed")
            return
        if "base" not in d:
            d.update(base=current, observed=current, mode=state.state, unit=unit)
            self.owner.save()
        enabled = [r for r in active if not r.cfg.get("climate_enabled")
                   or hass.states.is_state(r.cfg["climate_enabled"], "on")]
        if active and not enabled:
            explain("disabled_by_helper")
            return
        if any(r.held(CLIMATE) for r in active):
            explain("shared_thermostat_held")
            return
        if any(CLIMATE in r.busy for r in rooms):
            return
        chosen = enabled or rooms
        for room in chosen:
            room.read_metrics()
        reason, plan = plan_climate(state, [self.demand(room) for room in chosen], d["base"], unit)
        detail = {"reason": reason, "baseline": d["base"], "rooms": [r.area for r in chosen]}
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
        d.update(expected=plan.data["temperature"], last=now, writes=[*writes, now])
        self.owner.save()
        writer.submit(CLIMATE, plan, reason)
