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

from . import equipment, spatial
from .air import advisories, ventilation
from .airspace import AirInputs, read_airspace
from .awareness import Awareness
from .common import changes_thermostat, service_targets, valid
from .const import AIR_DEFAULTS, DOMAIN, LIGHTING
from .corrections import Corrections
from .filtration import Filtration
from .forms import ACTUATORS, flatten
from .lighting import light_plan, safe_targets
from .measurements import METRICS, measure
from .wake import Wake
from .zone import CLIMATE

_LOGGER = logging.getLogger(__name__)


class Room:
    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self.cfg = flatten(entry.options)
        self.area = entry.data["area_id"]
        self.manager = hass.data[DOMAIN]
        self.wake = None
        self.bulbs = tuple(self.cfg.get("bulbs", ()))
        self.scopes = {LIGHTING: self.bulbs} if self.bulbs else {}
        self.equipment = {self.cfg[k]: k for k in ACTUATORS if self.cfg.get(k)}
        self.scopes.update({k: (eid,) for eid, k in self.equipment.items()})
        if thermostat := self.cfg.get("thermostat"):
            self.scopes[CLIMATE] = (thermostat,)
        if self.cfg.get("plans"):
            if self.bulbs:
                self.scopes["wake"] = self.bulbs
            if script := self.cfg.get("alarm_script"):
                self.scopes["alarm"] = (script,)
        self.zone = None
        self.environment_pending = None
        self.metrics = {metric: None for metric in METRICS if self.cfg.get(metric)}
        self.air_key = self.cfg.get("airspace", "").casefold()
        self.air_inputs = AirInputs(self)
        self.advice = []
        self.store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}", atomic_writes=True)
        self.subscribers = set()
        self.decisions = {}
        self.cancels = []
        self.expected = {}
        self.light_owner = {}
        self.jobs = {}
        self.before_outage = {}
        self.settling = {}
        self.vacancy_cancel = None
        self.pending = None
        self.occupied = None
        self.closed = True
        self.now = time

    async def load(self):
        self.saved = await self.store.async_load() or {}
        # Opening and saving a pre-0.3 room adds default fields, not new permissions.
        mapping = self.saved.get("mapping")
        if mapping and mapping != self.cfg:
            mapping = {**AIR_DEFAULTS, **mapping}
        # A new mapping must never inherit permission to operate new equipment.
        if mapping != self.cfg:
            self.saved = {"mapping": dict(self.cfg), "active": {}, "holds": {}, "last": {},
                          "wake_ledger": self.saved.get("wake_ledger", {})}
        self.active = self.saved["active"]
        self.holds = self.saved["holds"]
        self.last = self.saved["last"]
        self.awareness = Awareness(self)
        self.corrections = Corrections(self)
        self.filtration = Filtration(self) if "purifier" in self.scopes else None
        if self.cfg.get("plans"):
            self.wake = Wake(self)
        self.check_owner()
        self.occupied = self.awareness.presence()
        self.read_metrics()
        for scope in list(self.holds):
            if self.held(scope):
                self.decisions[scope] = ("held", self.holds[scope])

    def check_owner(self):
        if not (eid := self.cfg.get("thermostat")):
            return
        epoch = self.manager.data.get(eid, {}).get("epoch", 0)
        claimed = self.manager.claimed(eid)
        if claimed or self.saved.get("epoch", 0) != epoch:
            self.cancel_write(CLIMATE)
            self.active[CLIMATE] = False
            self.saved["epoch"] = epoch
            self.save()
            self.report(CLIMATE, "blocked", reason="zone_owned" if claimed else "owner_changed")

    def comfort_sleep(self):
        actual = self.awareness.sleeping()
        return actual if actual is not False else self.awareness.night()

    def start(self):
        self.cancels.append(async_at_started(self.hass, self._started))

    @callback
    def _started(self, hass):
        self.closed = False
        self.occupied = self.awareness.presence()
        self.last_occupied = self.occupied
        self.last_night = self.awareness.night()
        if CLIMATE in self.scopes:
            self.zone = hass.data[DOMAIN].attach(self, self.cfg["thermostat"])
        watched = {eid for key in ("presence", "sleep", "buttons", "protected", "lights", "bulbs", *self.metrics)
                   for eid in self.cfg.get(key, ())}
        watched.update(self.equipment)
        watched.update(self.air_inputs.shared)
        self.air_inputs.start()
        watched.update(self.cfg.get("outdoor_pm25", ()))
        watched.update(self.awareness.watched)
        if self.wake:
            watched.update(self.wake.watched)
        watched.update(self.cfg[k] for k in ("low_helper", "high_helper", "thermostat", "climate_enabled")
                       if self.cfg.get(k))
        self.cancels.extend((
            async_track_state_change_event(hass, watched, self.changed),
            hass.bus.async_listen(EVENT_CALL_SERVICE, self.called),
            async_track_time_interval(hass, self.tick, timedelta(seconds=30)),
        ))
        self.next_adjust = self.now() + 300
        self.read_metrics()
        if self.occupied is False and self.holds:
            self.start_vacancy_timer()
        self.manager.register(self)
        spatial.changed(self.manager)
        if self.air_key or (self.filtration and not self.active.get("purifier")):
            self.schedule_environment()
        if self.wake:
            self.wake.start()
        self.update()

    async def stop(self):
        self.closed = True
        self.manager.detach(self)
        spatial.changed(self.manager)
        if self.wake:
            await self.wake.stop()
        if self.environment_pending:
            self.environment_pending.cancel()
        for cancel in self.cancels:
            cancel()
        if self.vacancy_cancel:
            self.vacancy_cancel()
        if self.pending:
            self.pending.cancel()
        for timer in self.settling.values():
            timer.cancel()
        if jobs := list(self.jobs.values()):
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
        self.metric_unit = self.hass.config.units.temperature_unit
        now = self.now()
        for metric in self.metrics:
            ids = self.cfg[metric]
            if self.air_inputs.pending and metric in ("pm25", "co2", "voc"):
                ids = [eid for eid in ids if eid not in self.air_inputs.pending]
            self.metrics[metric] = measure(self.hass, metric, ids, now)
        self.advice = advisories(self.metrics.get("co2"), self.metrics.get("voc"),
                                 self.cfg["co2_limit"], self.cfg["voc_limit"])
        if self.filtration or self.air_key:
            self.air = read_airspace(self, now)
        if "co2" in self.metrics or "voc" in self.metrics:
            sources = self.cfg.get("outdoor_pm25", ())
            limit = self.cfg.get("smoke_limit", AIR_DEFAULTS["smoke_limit"])
            outdoor = None
            incomplete = False
            for eid in sources:
                sample = self.air_inputs.particles((eid,), now)
                if sample is None:
                    incomplete = True
                elif outdoor is None or sample > outdoor:
                    outdoor = sample
            # One smoke reading vetoes ventilation. A partial low set cannot clear it.
            if incomplete and outdoor is not None and outdoor < limit:
                outdoor = None
            complete = all(self.metrics[k] is not None for k in ("co2", "voc") if k in self.metrics)
            state, reasons, status = ventilation(self.advice, complete, outdoor, bool(sources), limit)
            attrs = {"reasons": reasons, "co2_ppm": self.metrics.get("co2"), "voc_ppb": self.metrics.get("voc")}
            if sources:
                attrs.update(outdoor_pm25=outdoor, outdoor=status)
            self.ventilation = state, attrs

    def schedule_environment(self):
        if (self.metrics or self.zone or self.filtration or self.air_key) and not self.environment_pending:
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
        self.manager.notify(self.entry.entry_id)
        self.update()

    def update(self):
        for fn in tuple(self.subscribers):
            fn()

    def report(self, scope, status, **attrs):
        if self.decisions.get(scope) != (status, attrs):
            self.decisions[scope] = (status, attrs)
            self.update()

    async def enable(self, scope, enabled):
        if enabled and scope == CLIMATE:
            eid = self.cfg["thermostat"]
            if self.manager.claimed(eid):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="zone_owned",
                                         translation_placeholders={"thermostat": eid})
            self.saved["epoch"] = self.manager.data.get(eid, {}).get("epoch", 0)
        self.active[scope] = enabled
        if not enabled:
            if scope == "purifier":
                self.filtration.release()
                self.filtration.corrections.invalidate()
            if self.wake and scope in (LIGHTING, "wake"):
                self.wake.manual()
            self.cancel_write(scope)
        if self.held(scope):
            self.update()
        else:
            self.report(scope, "idle" if enabled else "observing")
        await self.store.async_save(self.saved)

    def cancel_write(self, scope):
        if scope == LIGHTING:
            if self.pending:
                self.pending.cancel()
                self.pending = None
            for timer in self.settling.values():
                timer.cancel()
            self.settling.clear()
        if (task := self.jobs.get(scope)) and task is not asyncio.current_task():
            task.cancel()
        for eid in self.scopes.get(scope, ()):
            if eid in self.light_owner and self.light_owner[eid] != scope:
                continue
            self.expected.pop(eid, None)
            self.light_owner.pop(eid, None)

    def held(self, scope):
        if (hold := self.holds.get(scope)) is None:
            return False
        if hold["until"] and self.now() >= hold["until"]:
            del self.holds[scope]
            self.save()
            return False
        return True

    def pause(self, scope, source):
        if scope == "purifier":
            self.filtration.release()
            if source == "service_failed":
                self.filtration.corrections.invalidate()
        if scope == LIGHTING and self.wake:
            self.wake.manual()
        self.cancel_write(scope)
        minutes = self.cfg["hold"]
        self.holds[scope] = {"source": source, "until": self.now() + minutes * 60 if minutes else None}
        if self.occupied is False:
            self.start_vacancy_timer()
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
        domain, service = data["domain"], data["service"]
        if domain not in ("light", "homeassistant", "fan", "cover", "humidifier", "climate", "scene"):
            return
        if any(event.context.id == expected[0] for expected in self.expected.values()):
            return
        ids = service_targets(self.hass, data)
        if (self.zone and self.zone.rooms[0] is self and self.zone.eid in ids
                and changes_thermostat(data) and event.context.id != self.zone.own_context):
            self.zone.override(service)
        for eid in ids.intersection(self.equipment):
            if self.equipment[eid] == "purifier":
                self.filtration.corrections.called(data, event.context)
            self.pause(self.equipment[eid], service)
        if self.bulbs and ids.intersection((*self.bulbs, *self.cfg["lights"], *self.cfg.get("scenes", ()))):
            self.corrections.called(ids, data, event.context)
            self.pause(LIGHTING, service)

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

    def observe_light(self, eid, state):
        if timer := self.settling.pop(eid, None):
            timer.cancel()
        if self.own_light(state):
            self.corrections.confirmed(state)
            if (state.state == "on" and self.occupied is False and LIGHTING not in self.jobs
                    and not (self.wake and self.wake.suppress_lighting())):
                self.schedule("exit")
            return
        # A power report may precede brightness or color. Never defer an off
        # report, a button, a scene or an external service call.
        expected = self.expected.get(eid)
        if (state.state == "on" and expected and expected[2].service == "light.turn_on"
                and (remaining := expected[1] - self.now()) > 0):
            self.settling[eid] = self.hass.loop.call_later(remaining, self.light_unconfirmed, eid)
            return
        self.pause(LIGHTING, eid)

    def light_unconfirmed(self, eid):
        self.settling.pop(eid, None)
        if not self.closed:
            self.pause(LIGHTING, eid)

    @callback
    def changed(self, event):
        if self.closed:
            return
        eid, old, new = (event.data[k] for k in ("entity_id", "old_state", "new_state"))
        self.awareness.changed(eid, old, new)
        self.air_inputs.changed(eid, old, new)
        if self.wake:
            self.wake.changed(eid, old, new)
        if eid in self.cfg.get("buttons", ()):
            if self.bulbs and old and valid(new) and old.state != new.state and new.attributes.get("event_type"):
                self.corrections.button()
                self.pause(LIGHTING, eid)
        elif eid in self.bulbs or eid in self.equipment:
            if not valid(new):
                if self.equipment.get(eid) == "purifier":
                    self.filtration.corrections.invalidate()
                if eid in self.bulbs:
                    self.corrections.manual(eid, old, new)
                if valid(old):
                    self.before_outage[eid] = old
            else:
                previous = self.before_outage.pop(eid, old)
                keys = (("brightness", "color_temp_kelvin", "color_mode", "xy_color", "effect")
                        if eid in self.bulbs else ("percentage", "preset_mode", "current_position", "humidity", "mode"))
                if valid(previous) and (previous.state != new.state or any(
                        previous.attributes.get(k) != new.attributes.get(k) for k in keys)):
                    if eid in self.bulbs:
                        if not self.own_light(new):
                            self.corrections.manual(eid, previous, new)
                        self.observe_light(eid, new)
                    elif self.equipment[eid] == "purifier":
                        pending = self.expected.get(eid)
                        if self.filtration.matches(new, pending) and equipment.matches(new, pending, self.now()):
                            self.filtration.confirmed(new, self.expected.pop(eid)[2])
                        else:
                            self.filtration.manual(previous, new)
                            self.pause("purifier", eid)
                    elif not equipment.matches(new, self.expected.get(eid), self.now()):
                        self.pause(self.equipment[eid], eid)
        elif self.zone and eid == self.zone.eid:
            if self.zone.rooms[0] is self:
                self.zone.observe(old, new)
        if eid in self.cfg.get("presence", ()) or eid in self.awareness.watched:
            self.presence_changed()
        if self.bulbs and self.awareness.sleeping() is not False and LIGHTING in self.jobs:
            if any(e in self.expected and self.expected[e][2].service == "light.turn_on" for e in self.bulbs):
                self.cancel_write(LIGHTING)
        if eid not in self.bulbs and eid not in self.cfg.get("buttons", ()):
            self.schedule_environment()
        self.update()

    def start_vacancy_timer(self):
        if self.vacancy_cancel is None:
            self.vacancy_cancel = async_call_later(self.hass, self.cfg["vacancy"], self.vacated)

    def presence_changed(self):
        signal = self.awareness.presence()
        if signal is False and (self.last_occupied or self.holds):
            self.occupied = self.last_occupied
            self.start_vacancy_timer()
            return
        if self.vacancy_cancel:
            self.vacancy_cancel()
            self.vacancy_cancel = None
        previous, self.occupied = self.occupied, signal
        if signal is not None:
            self.last_occupied = signal
        if previous is False and signal is True:
            self.schedule("enter")

    @callback
    def vacated(self, _now):
        self.vacancy_cancel = None
        if not self.closed and self.awareness.presence() is False:
            self.occupied = self.last_occupied = False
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
        self.awareness.tick()
        self.presence_changed()
        self.corrections.tick()
        if self.filtration:
            self.filtration.corrections.tick()
        if self.wake:
            self.wake.tick()
        self.schedule_environment()
        night = self.awareness.night()
        if self.now() >= self.next_adjust or night != self.last_night:
            self.last_night = night
            self.next_adjust = self.now() + 300
            if self.occupied and not self.vacancy_cancel:
                self.schedule("adjust")
        else:
            spatial.check_spill(self)

    def schedule(self, edge):
        # Coalesce events from one loop turn, giving direct button events priority.
        if self.pending:
            if edge in ("adjust", "spill"):
                return
            self.pending.cancel()
        self.pending = self.hass.loop.call_soon(self.evaluate_light, edge)

    @callback
    def evaluate_light(self, edge):
        self.pending = None
        if self.closed or not self.bulbs or self.held(LIGHTING):
            return
        if self.wake and self.wake.suppress_lighting():
            self.report(LIGHTING, "idle", reason="wake_ramp")
            return
        if self.awareness.presence() is not (edge != "exit"):
            return
        now = self.now()
        spill, daylight = spatial.light_guards(self, edge, now)
        if edge == "spill" and not spill:
            return
        reason, plan = light_plan(self.hass, self.cfg, self.bulbs, edge, self.awareness.sleeping(),
                                  now, night=self.awareness.night(), spill=spill, daylight=daylight)
        if plan is None:
            self.report(LIGHTING, "idle", reason=reason)
            return
        self.submit(LIGHTING, plan, reason)

    def submit(self, scope, plan, reason, dwell=0, attrs=None) -> bool:
        if self.closed or self.held(scope) or scope in self.jobs:
            return False
        if scope == CLIMATE and self.manager.claimed(self.cfg["thermostat"]):
            return False
        if scope == "wake" and (self.held(LIGHTING) or LIGHTING in self.jobs
                                or safe_targets(self.hass, self.cfg, self.bulbs)):
            return False
        detail = dict(reason=reason, service=plan.service, targets=list(plan.targets), parameters=plan.data)
        if attrs:
            detail.update(attrs)
        if not self.active.get(scope):
            self.report(scope, "would_" + plan.service.split(".")[1], **detail)
            return False
        if not set(plan.targets).issubset(self.scopes[scope]) or any(
                not valid(self.hass.states.get(eid)) for eid in plan.targets):
            self.report(scope, "blocked", reason="unavailable_or_unmapped")
            return False
        now = self.now()
        if now - self.last.get(scope, 0) < dwell:
            self.report(scope, "waiting", **detail)
            return False
        ctx = Context()
        if scope == CLIMATE:
            self.zone.own_context = ctx.id
        timeout = 90 if scope in ("blind", "vent") else 30 if scope == "purifier" else 15
        for eid in plan.targets:
            self.expected[eid] = (ctx.id, now + timeout, plan)
            if scope in (LIGHTING, "wake"):
                self.light_owner[eid] = scope
        self.last[scope] = now
        if scope == LIGHTING:
            self.corrections.automatic(plan, self.awareness.night())
        elif scope == "purifier":
            self.filtration.sent(detail)
        self.save()
        task = self.hass.async_create_task(self.send(scope, plan, ctx, detail), eager_start=True)
        if not task.done():
            self.jobs[scope] = task
        return True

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
            if not self.closed and self.active.get(scope) and not self.held(scope):
                if scope == "purifier":
                    # Some units publish their new state after the service returns.
                    eid = plan.targets[0]
                    if eid in self.expected:
                        self.expected[eid] = (ctx.id, self.now() + 15, plan)
                    # A door or bedtime may have changed while this job was busy.
                    self.schedule_environment()
                self.report(scope, "sent", **detail)
                if scope == LIGHTING and service == "turn_on" and self.occupied is False:
                    self.schedule("exit")
        finally:
            self.jobs.pop(scope, None)
