"""Event-driven room controller. Device observations always precede new plans."""

import asyncio
from datetime import timedelta
import logging
from time import time

from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import Context, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later, async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store

from . import equipment
from .common import valid
from .const import DOMAIN, LIGHTING
from .forms import ACTUATORS, flatten
from .lighting import light_plan
from .measurements import METRICS, measure
from .zone import CLIMATE

_LOGGER = logging.getLogger(__name__)


class Room:
    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self.cfg = flatten(entry.options)
        self.area = entry.data["area_id"]
        self.bulbs = tuple(self.cfg.get("bulbs", ()))
        self.scopes = {LIGHTING: self.bulbs} if self.bulbs else {}
        self.equipment = {self.cfg[k]: k for k in ACTUATORS if self.cfg.get(k)}
        self.scopes.update({k: (eid,) for eid, k in self.equipment.items()})
        if thermostat := self.cfg.get("thermostat"):
            self.scopes[CLIMATE] = (thermostat,)
        self.zone = None
        self.environment_pending = None
        self.metrics = {metric: None for metric in METRICS if self.cfg.get(metric)}
        self.advice = []
        self.store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}", atomic_writes=True)
        self.subscribers = set()
        self.decisions = {}
        self.cancels = []
        self.expected = {}
        self.busy = set()
        self.jobs = set()
        self.vacancy_cancel = None
        self.pending = None
        self.occupied = None
        self.closed = True
        self.now = time

    async def load(self):
        self.saved = await self.store.async_load() or {}
        # A new mapping must never inherit permission to operate new equipment.
        if self.saved.get("mapping") != dict(self.cfg):
            self.saved = {"mapping": dict(self.cfg), "active": {}, "holds": {}, "last": {}}
        self.active = self.saved["active"]
        self.holds = self.saved["holds"]
        self.last = self.saved["last"]
        self.occupied = self.signal("presence")
        self.read_metrics()
        for scope in list(self.holds):
            if self.held(scope):
                self.decisions[scope] = ("held", self.holds[scope])

    def start(self):
        self.cancels.append(async_at_started(self.hass, self._started))

    @callback
    def _started(self, hass):
        self.closed = False
        self.occupied = self.signal("presence")
        if CLIMATE in self.scopes:
            self.zone = hass.data[DOMAIN].attach(self, self.cfg["thermostat"])
        watched = {eid for key in ("presence", "sleep", "buttons", "protected", "lights", "bulbs", *self.metrics)
                   for eid in self.cfg.get(key, ())}
        watched.update(self.equipment)
        watched.update(self.cfg[k] for k in ("low_helper", "high_helper", "thermostat", "climate_enabled")
                       if self.cfg.get(k))
        self.cancels.extend((
            async_track_state_change_event(hass, watched, self.changed),
            hass.bus.async_listen(EVENT_CALL_SERVICE, self.called),
            async_track_time_interval(hass, self.tick, timedelta(seconds=30)),
        ))
        self.next_adjust = self.now() + 300
        self.read_metrics()
        self.update()

    async def stop(self):
        self.closed = True
        self.hass.data[DOMAIN].detach(self)
        if self.environment_pending:
            self.environment_pending.cancel()
        for cancel in self.cancels:
            cancel()
        if self.vacancy_cancel:
            self.vacancy_cancel()
        if self.pending:
            self.pending.cancel()
        if jobs := list(self.jobs):
            for task in jobs:
                task.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
        await self.store.async_save(self.saved)

    def save(self):
        self.store.async_delay_save(lambda: self.saved, 1)

    def signal(self, field):
        states = [self.hass.states.get(eid) for eid in self.cfg.get(field, ())]
        if any(s and s.state == "on" for s in states):
            return True
        return False if all(s and s.state == "off" for s in states) else None

    def read_metrics(self):
        for metric in self.metrics:
            self.metrics[metric] = measure(self.hass, metric, self.cfg[metric], self.now())

    def schedule_environment(self):
        if (self.metrics or self.zone) and not self.environment_pending:
            self.environment_pending = self.hass.loop.call_soon(self.evaluate_environment)

    @callback
    def evaluate_environment(self):
        self.environment_pending = None
        if self.closed:
            return
        self.read_metrics()
        equipment.evaluate(self)
        if self.zone:
            self.zone.schedule()
        self.update()

    def update(self):
        for fn in tuple(self.subscribers):
            fn()

    def report(self, scope, status, **attrs):
        if self.decisions.get(scope) != (status, attrs):
            self.decisions[scope] = (status, attrs)
            self.update()

    async def enable(self, scope, enabled):
        self.active[scope] = enabled
        self.report(scope, "idle" if enabled else "observing")
        await self.store.async_save(self.saved)

    def held(self, scope):
        if (hold := self.holds.get(scope)) is None:
            return False
        if hold["until"] and self.now() >= hold["until"]:
            del self.holds[scope]
            self.save()
            return False
        return True

    def pause(self, scope, source):
        minutes = self.cfg["hold"]
        self.holds[scope] = {"source": source, "until": self.now() + minutes * 60 if minutes else None}
        self.save()
        self.report(scope, "held", **self.holds[scope])

    def resume(self):
        for scope in list(self.holds):
            self.report(scope, "idle")
        self.holds.clear()
        self.save()
        self.update()

    @callback
    def called(self, event):
        if self.closed:
            return
        data = event.data
        domain = data["domain"]
        if domain not in ("light", "homeassistant", "fan", "cover", "humidifier", "climate"):
            return
        target = data["service_data"]
        ids = target.get("entity_id", ()) or ()
        ids = {ids} if isinstance(ids, str) else set(ids)
        if (self.zone and self.zone.rooms[0] is self and self.zone.eid in ids
                and data["service"] in ("set_temperature", "set_hvac_mode", "turn_on", "turn_off", "toggle")
                and event.context.id != self.zone.own_context):
            self.zone.override(data["service"])
        if any(event.context.id == expected[0] for expected in self.expected.values()):
            return
        for eid in ids.intersection(self.equipment):
            self.pause(self.equipment[eid], data["service"])
        if self.bulbs and ids.intersection((*self.bulbs, *self.cfg["lights"])):
            self.pause(LIGHTING, data["service"])

    def own_light(self, state):
        expected = self.expected.get(state.entity_id)
        if not expected or expected[1] < self.now():
            return False
        _, _, action = expected
        if action.service == "light.turn_off":
            return state.state == "off"
        if state.state != "on":
            return False
        a = state.attributes
        if a.get("brightness") is not None and abs(a["brightness"] / 2.55 - action.data["brightness_pct"]) > 5:
            return False
        if a.get("color_temp_kelvin") and "color_temp_kelvin" in action.data:
            return abs(a["color_temp_kelvin"] - action.data["color_temp_kelvin"]) <= 100
        return a.get("color_mode") not in ("hs", "rgb", "xy") or "color_temp" not in a.get("supported_color_modes", ())

    @callback
    def changed(self, event):
        if self.closed:
            return
        eid, old, new = (event.data[k] for k in ("entity_id", "old_state", "new_state"))
        if eid in self.cfg.get("buttons", ()):
            if old and valid(new) and old.state != new.state and new.attributes.get("event_type"):
                self.pause(LIGHTING, eid)
        elif eid in self.bulbs:
            keys = ("brightness", "color_temp_kelvin", "color_mode", "xy_color", "effect")
            if (valid(old) and valid(new) and (old.state != new.state or any(
                    old.attributes.get(k) != new.attributes.get(k) for k in keys)) and not self.own_light(new)):
                self.pause(LIGHTING, eid)
        elif eid in self.equipment:
            keys = ("percentage", "preset_mode", "current_position", "humidity", "mode")
            if (valid(old) and valid(new) and (old.state != new.state or any(
                    old.attributes.get(k) != new.attributes.get(k) for k in keys))
                    and not equipment.matches(new, self.expected.get(eid), self.now())):
                self.pause(self.equipment[eid], eid)
        elif self.zone and eid == self.zone.eid:
            if self.zone.rooms[0] is self:
                self.zone.observe(old, new)
        elif eid in self.cfg["presence"]:
            self.presence_changed()
        if eid not in self.bulbs and eid not in self.cfg.get("buttons", ()):
            self.schedule_environment()
        self.update()

    def presence_changed(self):
        signal = self.signal("presence")
        if signal is False and self.occupied is True:
            if self.vacancy_cancel is None:
                self.vacancy_cancel = async_call_later(self.hass, self.cfg["vacancy"], self.vacated)
            return
        if self.vacancy_cancel:
            self.vacancy_cancel()
            self.vacancy_cancel = None
        previous, self.occupied = self.occupied, signal
        if previous is False and signal is True:
            self.schedule("enter")

    @callback
    def vacated(self, _now):
        self.vacancy_cancel = None
        if not self.closed and self.signal("presence") is False:
            self.occupied = False
            self.resume()
            self.schedule("exit")
            self.schedule_environment()

    @callback
    def tick(self, _now):
        if self.closed:
            return
        for scope in list(self.holds):
            if not self.held(scope):
                self.report(scope, "idle")
        self.schedule_environment()
        if self.now() >= self.next_adjust:
            self.next_adjust = self.now() + 300
            if self.occupied and not self.vacancy_cancel:
                self.schedule("adjust")

    def schedule(self, edge):
        # Coalesce events from one loop turn, giving direct button events priority.
        if self.pending:
            self.pending.cancel()
        self.pending = self.hass.loop.call_soon(self.evaluate_light, edge)

    @callback
    def evaluate_light(self, edge):
        self.pending = None
        if self.closed or not self.bulbs or self.held(LIGHTING):
            return
        if self.signal("presence") is not (edge != "exit"):
            return
        reason, plan = light_plan(self.hass, self.cfg, self.bulbs, edge, self.signal("sleep"), self.now())
        if plan is None:
            self.report(LIGHTING, "idle", reason=reason)
            return
        self.submit(LIGHTING, plan, reason)

    def submit(self, scope, plan, reason, dwell=0):
        if self.closed or self.held(scope) or scope in self.busy:
            return
        detail = dict(reason=reason, service=plan.service, targets=list(plan.targets), parameters=plan.data)
        if not self.active.get(scope):
            self.report(scope, "would_" + plan.service.split(".")[1], **detail)
            return
        if not set(plan.targets).issubset(self.scopes[scope]) or any(
                not valid(self.hass.states.get(eid)) for eid in plan.targets):
            self.report(scope, "blocked", reason="unavailable_or_unmapped")
            return
        now = self.now()
        if now - self.last.get(scope, 0) < dwell:
            self.report(scope, "waiting", **detail)
            return
        ctx = Context()
        if scope == CLIMATE:
            self.zone.own_context = ctx.id
        for eid in plan.targets:
            self.expected[eid] = (ctx.id, now + (90 if scope in ("blind", "vent") else 15), plan)
        self.last[scope] = now
        self.save()
        self.busy.add(scope)
        task = self.hass.async_create_task(self.send(scope, plan, ctx, detail), eager_start=True)
        self.jobs.add(task)
        task.add_done_callback(self.jobs.discard)

    async def send(self, scope, plan, ctx, detail):
        domain, service = plan.service.split(".")
        try:
            async with asyncio.timeout(30):
                await self.hass.services.async_call(
                    domain, service, {"entity_id": list(plan.targets), **plan.data}, blocking=True, context=ctx
                )
        except (HomeAssistantError, TimeoutError, OSError) as err:
            _LOGGER.warning("%s failed in %s: %s", plan.service, self.entry.title, err)
            if not self.closed:
                if scope == CLIMATE:
                    self.zone.override("service_failed")
                else:
                    self.pause(scope, "service_failed")
        else:
            if not self.closed and not self.held(scope):
                self.report(scope, "sent", **detail)
        finally:
            self.busy.discard(scope)
