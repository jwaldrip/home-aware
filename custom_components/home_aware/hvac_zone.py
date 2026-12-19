"""Explicit thermostat ownership spanning one or more Home Aware rooms."""

import asyncio
from contextlib import suppress
from dataclasses import replace
from datetime import timedelta
import logging
from time import time

from homeassistant.const import EVENT_CALL_SERVICE, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.temperature import display_temp

from . import spatial
from .actuator import Actuator, HandoffError, matches, read_device, signature
from .climate_policy import _setpoint, plan_climate
from .common import authorized_thermostat_call, changes_thermostat, local_time, valid
from .const import DOMAIN, HVAC_ZONE
from .force_policy import REST, force_target, in_window, plan_force
from .measurements import convert
from .zone import Zone

_LOGGER = logging.getLogger(__name__)
INVALID = {"invalid_room_temperature", "invalid_comfort_band", "unknown_sleep", "unknown_presence",
           "invalid_limits", "invalid_force_targets", "unrestorable_mode", "invalid_thermostat",
           "unsupported_target", "unit_mismatch"}


class HvacZone:
    def __init__(self, hass, entry):
        self.hass, self.entry = hass, entry
        self.manager = hass.data[DOMAIN]
        self.eid = entry.data["thermostat"]
        self.cfg = dict(entry.options)
        self.members = [self.cfg["priority"], *(key for key in self.cfg["rooms"] if key != self.cfg["priority"])]
        self.scopes = {HVAC_ZONE: (self.eid,)}
        self.decisions = {}
        self.subscribers = set()
        self.cancels = []
        self.store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}", atomic_writes=True)
        self.actuator = Actuator(self)
        self.now = time
        self.closed = True
        self.job = None
        self.dirty = False
        self.preview = {}
        self.switch_lock = asyncio.Lock()
        self.safety_interrupt = False

    async def load(self):
        self.saved = await self.store.async_load() or {}
        mapping = {"thermostat": self.eid, **self.cfg}
        if self.saved.get("mapping") != mapping:
            self.saved.update(mapping=mapping, active={HVAC_ZONE: False})
        self.active = self.saved["active"]
        self.memory = self.saved.setdefault("memory", {})
        self.shared = self.manager.data.setdefault(self.eid, {})
        # Require fresh demand before any start, but preserve the stop threshold
        # of a limit-driven run across restarts.
        self.memory.pop("want", None)
        self.memory.pop("want_since", None)
        self.report("observing" if not self.enabled else "idle", "startup")

    @property
    def enabled(self):
        return self.active.get(HVAC_ZONE, False)

    def settings(self):
        unit = str(self.hass.config.units.temperature_unit)
        if unit == self.cfg["unit"]:
            return self.cfg
        converted = {key: convert(self.cfg[key], self.cfg["unit"], unit)
                     for key in ("heat_to", "cool_to", "floor", "ceiling")}
        return {**self.cfg, **converted, "unit": unit}

    def reset_want(self):
        for key in ("want", "want_since", "want_limit"):
            self.memory.pop(key, None)
        self.preview.clear()

    def report(self, state, reason, **attrs):
        rooms = [self.hass.config_entries.async_get_entry(key) for key in self.members]
        names = [entry.title if entry else "missing" for entry in rooms]
        details = {"reason": reason, "thermostat": self.eid, "strategy": self.cfg["strategy"],
                   "rooms": names, "priority": names[0], "in_window": self.window(), **attrs}
        self.decisions[HVAC_ZONE] = (state, details)
        for fn in tuple(self.subscribers):
            fn()

    def window(self):
        return in_window(self.cfg, local_time(self.hass, self.now()))

    async def persist(self):
        await self.store.async_save(self.saved)

    def start(self):
        self.cancels.append(async_at_started(self.hass, self.started))

    @callback
    def started(self, hass):
        self.closed = False
        self.manager.controllers[self.eid] = self
        self.cancel_shutdown = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self.shutdown)
        self.cancels.extend((async_track_state_change_event(hass, (self.eid,), self.changed),
                             hass.bus.async_listen(EVENT_CALL_SERVICE, self.called),
                             async_track_time_interval(hass, self.tick, timedelta(seconds=30))))
        self.schedule()

    async def called(self, event):
        if (event.context.id != self.actuator.context and changes_thermostat(event.data)
                and await authorized_thermostat_call(self.hass, event, self.eid)):
            self.override(event.data["service"])

    @callback
    def changed(self, event):
        self.actuator.observe(event.data["old_state"], event.data["new_state"])
        self.schedule()

    @callback
    def tick(self, _now):
        self.schedule()

    def forget_ownership(self):
        self.reset_want()
        for key in ("snapshot", "pending", "observed", "transition"):
            self.saved.pop(key, None)
        self.memory.pop("action", None)
        self.memory.pop("last_direction", None)

    def override(self, source):
        # An outside writer now owns the thermostat. Never restore over them.
        if self.job and self.job is not asyncio.current_task():
            self.job.cancel()
        self.forget_ownership()
        self.safety_interrupt = False
        self.shared.pop("handoff", None)
        self.manager.save()
        self.actuator.response.set()
        minutes = self.cfg["hold"]
        self.saved["hold"] = {"source": source, "until": self.now() + minutes * 60 if minutes else None}
        self.store.async_delay_save(lambda: self.saved, 1)
        self.report("held", "manual_override", **self.saved["hold"])

    def resume(self):
        self.saved.pop("hold", None)
        ir.async_delete_issue(self.hass, DOMAIN, f"handoff_{self.eid}")
        self.store.async_delay_save(lambda: self.saved, 1)
        self.schedule()

    def schedule(self):
        if self.closed:
            return
        self.dirty = True
        pending = self.saved.get("pending")
        if (pending and self.job and not self.safety_interrupt and self.cfg["strategy"] == "forced"
                and self.at_limit(pending["mode"]) and self.saved.get("transition") != "release"):
            self.safety_interrupt = True
            self.job.cancel()
        if self.job is None and not self.switch_lock.locked():
            self.job = self.hass.async_create_task(self.run(), eager_start=False)
            self.job.add_done_callback(self.finished)

    @callback
    def finished(self, task):
        if self.job is task:
            self.job = None
            if self.dirty:
                self.schedule()

    async def run(self):
        self.dirty = False
        try:
            await self.evaluate()
        except asyncio.CancelledError:
            if not self.safety_interrupt:
                raise
            self.safety_interrupt = False
            await self.fail_safe()
        except (HomeAssistantError, TimeoutError, OSError) as err:
            _LOGGER.warning("HVAC command failed for %s: %s", self.eid, err)
            await self.fail_safe()

    async def enable(self, scope, enabled):
        async with self.switch_lock:
            if enabled and self.shared.get("fault"):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="zone_owned",
                                         translation_placeholders={"thermostat": self.eid})
            if enabled and self.enabled:
                return
            self.active[HVAC_ZONE] = enabled
            if self.job:
                # An accepted command may still be waiting on a cloud echo.
                # Let it settle before comparing actual state with the baseline.
                if not self.actuator.dispatched:
                    self.job.cancel()
                with suppress(asyncio.CancelledError):
                    await self.job
            self.reset_want()
            if not enabled and self.saved.get("snapshot"):
                try:
                    await self.release()
                except (HomeAssistantError, TimeoutError, OSError):
                    await self.fail_safe()
            await self.persist()
            if not self.shared.get("fault"):
                self.report("idle" if enabled else "observing", "permission_changed")
        self.schedule()

    async def shutdown(self, _event):
        """Return owned equipment before a planned Core outage."""
        was_enabled = self.enabled
        self.closed = True
        if not self.saved.get("snapshot"):
            return
        await self.enable(HVAC_ZONE, False)
        if was_enabled and not self.shared.get("fault") and not self.saved.get("hold"):
            self.saved["stopped"] = signature(self.hass.states.get(self.eid))
            self.active[HVAC_ZONE] = True
            await self.persist()

    async def stop(self):
        self.closed = True
        self.manager.controllers.pop(self.eid, None)
        if hasattr(self, "cancel_shutdown"):
            self.cancel_shutdown()
        try:
            await self.enable(HVAC_ZONE, False)
            if self.shared.get("fault") and self.saved.get("snapshot"):
                # The entry and its Store can be deleted even when the device
                # is unreachable. The manager owns this one remaining handoff.
                self.shared["recovery"] = {"strategy": self.cfg["strategy"],
                                           "snapshot": self.saved["snapshot"],
                                           "pending": self.saved.get("pending"),
                                           "observed": self.saved.get("observed")}
                await self.manager.store.async_save(self.manager.data)
                self.manager.watch_recovery(self.eid)
                self.forget_ownership()
                await self.persist()
        finally:
            for cancel in self.cancels:
                cancel()

    def at_limit(self, mode):
        if mode not in ("heat", "cool"):
            return False
        cfg = self.settings()
        for key in self.members:
            if room := self.manager.rooms.get(key):
                room.read_metrics()
                temp = room.metrics.get("temperature")
                if temp is not None and ((mode == "heat" and temp >= cfg["ceiling"])
                                         or (mode == "cool" and temp <= cfg["floor"])):
                    return True
        return False

    def demands(self):
        requests = []
        priority = self.window()
        for key in self.members:
            room = self.manager.rooms.get(key)
            if room is None or room.closed or room.cfg.get("thermostat", self.eid) != self.eid:
                return "missing_room", []
            room.read_metrics()
            lead = key == self.members[0]
            participating = lead if priority else bool(room.occupied or room.comfort_sleep())
            if helper := room.cfg.get("climate_enabled"):
                if not self.hass.states.is_state(helper, "on"):
                    if lead and priority:
                        return "disabled_by_helper", []
                    participating = False
            demand = Zone.demand(room, participating)
            if demand.temperature is None or demand.sleeping is None:
                return "invalid_room_temperature" if demand.temperature is None else "unknown_sleep", []
            if lead and priority:
                demand = replace(demand, occupied=True)
            requests.append(demand)
        return None, requests

    def serves(self, room):
        if (not self.enabled or self.closed or self.saved.get("hold") or self.shared.get("fault")
                or room.entry.entry_id not in self.members):
            return False
        if self.cfg["strategy"] == "forced" and self.memory.get("action") not in ("heat", "cool"):
            return False
        if helper := room.cfg.get("climate_enabled"):
            if not self.hass.states.is_state(helper, "on"):
                return False
        return bool(room.occupied or room.comfort_sleep() or (self.window() and room.entry.entry_id == self.members[0]))

    def device(self):
        return read_device(self.hass, self.eid, self.now())

    def force_setpoint(self, mode, device, priority):
        cfg = self.settings()
        target = force_target(cfg, mode, device.grid, device.step)
        low, high = ((priority.sleep_low, priority.sleep_high) if priority.sleeping else (priority.low, priority.high))
        if (target is None or low is None or high is None or (mode == "heat" and target <= high)
                or (mode == "cool" and target >= low)):
            return None
        return target

    def gentle_plan(self, cfg, device, rooms, base):
        # The pre-dispatch check must use the same policy with current contacts.
        return plan_climate(device.state, rooms, base, cfg["unit"], native_grid=device.grid,
                            limits=(cfg["floor"], cfg["ceiling"]),
                            mixing=spatial.mixing_groups(self.manager, rooms, self.now()))

    def can_dispatch(self, mode, target):
        if mode == "off":
            return True
        if (self.closed or not self.enabled or self.saved.get("hold") or self.shared.get("fault")
                or self.shared.get("owner") != self.entry.entry_id):
            return False
        device = self.device()
        error, rooms = self.demands()
        if not device or error:
            return False
        cfg = self.settings()
        if (mode == "heat" and any(r.temperature >= cfg["ceiling"] for r in rooms)
                or mode == "cool" and any(r.temperature <= cfg["floor"] for r in rooms)):
            return False
        if cfg["strategy"] == "gentle":
            _, action = self.gentle_plan(cfg, device, rooms, self.saved["snapshot"]["target"])
            return (mode == device.state.state and action is not None
                    and action.data["temperature"] == target)
        _, intent = plan_force(cfg, rooms, dict(self.memory), self.now())
        expected = self.force_setpoint(mode, device, rooms[0])
        return self.window() and intent == mode and expected is not None and (target is None or expected == target)

    async def evaluate(self):
        now = self.now()
        state = self.hass.states.get(self.eid)
        if self.shared.get("fault"):
            if self.eid in self.manager.recoveries:
                self.report("fault", "check_thermostat")
                return
            if valid(state) and state.state == "off":
                self.clear_fault()
            elif self.saved.get("snapshot") and now - self.saved.get("retry", 0) >= 180:
                await self.fail_safe()
            else:
                self.report("fault", "check_thermostat")
            return
        if "stopped" in self.saved and valid(state) and not state.attributes.get("restored"):
            if self.saved.pop("stopped") != signature(state):
                self.override("changed_while_stopped")
                return
            await self.persist()
        if hold := self.saved.get("hold"):
            if not hold["until"] or now < hold["until"]:
                self.report("held", "manual_override", **hold)
                return
            self.saved.pop("hold")
            await self.persist()
        if self.shared.get("owner") != self.entry.entry_id:
            self.report("blocked", "ownership_changed")
            return
        cfg = self.settings()
        forced = cfg["strategy"] == "forced"
        snapshot = self.saved.get("snapshot")
        if snapshot and valid(state):
            # Recover an interrupted command from the journal. A third state
            # is outside control and must never be overwritten at startup.
            if pending := self.saved.get("pending"):
                if matches(pending, state) or signature(state) == pending["before"]:
                    await self.release()
                    return
                self.override("changed_while_stopped")
                return
            if signature(state) != self.saved.get("observed"):
                self.override("changed_while_stopped")
                return
            if self.saved.get("transition"):
                await self.release()
                return
        if forced and snapshot and self.at_limit(self.memory.get("action")):
            await self.actuator.command("off", releasing=True)
            confirmed = self.now()
            self.memory.update(action="off", last_end=confirmed, since=confirmed)
            self.reset_want()
            await self.persist()
            self.report("sent", "safety_stop")
            return
        if forced and not self.window():
            self.reset_want()
            await self.release()
            self.report("idle", "outside_window")
            return
        error, rooms = self.demands()
        device = self.device()
        if not device or device.state.state not in (("heat", "cool", "off") if forced else ("heat", "cool")):
            error = "thermostat_unavailable_or_unsupported"
        elif forced and not {"heat", "cool", "off"} <= set(device.state.attributes.get("hvac_modes", ())):
            error = "unsupported_modes"
        elif device.state.attributes.get("preset_mode") not in (None, "none", "manual"):
            error = "active_preset"
        if error:
            self.reset_want()
            if error == "missing_room" and any(not self.hass.config_entries.async_get_entry(k) for k in self.members):
                self.active[HVAC_ZONE] = False
                error = "member_removed"
                await self.persist()
            if snapshot:
                await self.release()
            self.report("blocked", error)
            return
        if not self.enabled and snapshot:
            await self.release()
            return
        if forced:
            await self.forced(cfg, device, rooms, now)
        else:
            await self.gentle(cfg, device, rooms, now)

    def baseline(self, device):
        if prior := self.shared.get("handoff"):
            if signature(device.state) in prior["states"]:
                return convert(prior["target"], prior["unit"], self.hass.config.units.temperature_unit)
            self.shared.pop("handoff")
            self.manager.save()
        return device.actual

    async def gentle(self, cfg, device, rooms, now):
        base = self.saved["snapshot"]["target"] if "snapshot" in self.saved else self.baseline(device)
        if self.saved.get("snapshot") and self.saved["snapshot"]["unit"] != cfg["unit"]:
            await self.release()
            return
        reason, plan = self.gentle_plan(cfg, device, rooms, base)
        if not plan:
            if self.saved.get("snapshot") and reason != "steady":
                await self.release()
            self.report("blocked" if reason in INVALID else "idle", reason, baseline=base)
            return
        target = plan.data["temperature"]
        if display_temp(self.hass, target, cfg["unit"], device.precision) == device.state.attributes.get("temperature"):
            self.report("idle", "steady", baseline=base)
            return
        writes = [t for t in self.shared.get("writes", []) if now - t < 86400]
        waiting = now - self.shared.get("last", 0) < 900 or len(writes) >= 24
        self.report("waiting" if waiting else "would_set_temperature", reason, baseline=base, parameters=plan.data)
        if waiting or not self.enabled:
            return
        self.take_over(device)
        self.shared.update(last=now, writes=[*writes, now])
        self.manager.save()
        await self.actuator.command(device.state.state, target)
        self.report("sent", reason, baseline=base, parameters=plan.data)

    def take_over(self, device):
        if "snapshot" not in self.saved:
            self.saved["snapshot"] = {"mode": device.state.state, "target": self.baseline(device),
                                      "unit": str(self.hass.config.units.temperature_unit)}
            self.shared.pop("handoff", None)
            self.manager.save()
            self.saved["observed"] = signature(device.state)

    async def forced(self, cfg, device, rooms, now):
        memory = self.memory if self.enabled else self.preview
        memory["mode"] = device.state.state
        reason, intent = plan_force(cfg, rooms, memory, now)
        if reason in INVALID:
            self.reset_want()
            await self.release()
            self.report("blocked", reason)
            return
        if not intent:
            action = memory.get("action")
            self.report("waiting" if memory.get("want") else "idle", reason, action=action, want=memory.get("want"))
            return
        if intent == "release":
            await self.release()
            self.report("blocked", reason)
            return
        target = None
        calls = []
        if device.state.state != intent:
            calls.append({"service": "climate.set_hvac_mode", "hvac_mode": intent})
        if intent != "off":
            target = self.force_setpoint(intent, device, rooms[0])
            if target is None:
                self.report("blocked", "invalid_force_targets")
                return
            calls.append({"service": "climate.set_temperature", "temperature": target})
        self.report("would_" + intent, reason, calls=calls)
        if not self.enabled:
            return
        self.take_over(device)
        self.saved["transition"] = intent
        if device.state.state != intent:
            await self.actuator.command(intent)
        if intent == "off":
            now = self.now()
            memory["last_end"] = now
        else:
            # Mode changes can replace the target feature and native grid.
            device = self.device()
            if device is None or device.state.state != intent or not self.can_dispatch(intent, None):
                raise HandoffError("lost_demand_or_capability")
            target = self.force_setpoint(intent, device, rooms[0])
            if target is None:
                raise HandoffError("no_safe_target")
            if device.actual != target:
                await self.actuator.command(intent, target)
            memory["starts"] = [s for s in memory.get("starts", []) if now - s < 86400] + [now]
            memory["last_direction"] = intent
        memory.update(action=intent, since=now)
        self.saved.pop("transition", None)
        memory.pop("want", None)
        memory.pop("want_since", None)
        self.saved["observed"] = signature(self.hass.states.get(self.eid))
        await self.persist()
        self.report("sent", reason, calls=calls)
        for key in self.members:
            if room := self.manager.rooms.get(key):
                room.schedule_environment()

    async def release(self):
        snapshot = self.saved.get("snapshot")
        if not snapshot:
            return
        mode = snapshot["mode"]
        cfg = self.settings()
        state = self.hass.states.get(self.eid)
        if not valid(state):
            raise HandoffError("cannot_restore")
        if not self.saved.get("pending") and signature(state) != self.saved.get("observed"):
            self.override("thermostat_changed")
            return
        self.saved["transition"] = "release"
        if (self.cfg["strategy"] == "forced" and mode != "off"
                and (self.at_limit(mode) or state.state not in ("off", mode)
                     or (state.state == "off" and self.memory.get("last_direction") not in (None, mode)
                         and self.now() - self.memory.get("last_end", 0) < REST))):
            # Never reverse a running compressor or re-energize a mode that
            # just hit a zone limit. Require a human to select a safe baseline.
            if state.state != "off":
                await self.actuator.command("off", releasing=True)
            self.active[HVAC_ZONE] = False
            self.saved["hold"] = {"source": "check_thermostat", "until": None}
            ir.async_create_issue(self.hass, DOMAIN, f"handoff_{self.eid}", is_fixable=False, is_persistent=True,
                                  severity=ir.IssueSeverity.WARNING, translation_key="zone_fault",
                                  translation_placeholders={"thermostat": self.eid})
            self.forget_ownership()
            self.memory["last_end"] = self.now()
            await self.persist()
            return
        if state.state != mode:
            if self.cfg["strategy"] == "gentle":
                self.override("mode_changed")
                return
            await self.actuator.command(mode, releasing=True)
        if mode != "off":
            device = self.device()
            if not device or device.state.state != mode:
                raise HandoffError("restore_mode_failed")
            native, low, high = device.grid
            target = _setpoint(convert(snapshot["target"], snapshot["unit"], native),
                               max(low, convert(cfg["floor"], cfg["unit"], native)),
                               min(high, convert(cfg["ceiling"], cfg["unit"], native)), low, device.step)
            requested = convert(target, native, cfg["unit"])
            if requested is None:
                raise HandoffError("no_restore_target")
            if device.actual != requested:
                await self.actuator.command(mode, requested, releasing=True)
        self.forget_ownership()
        self.memory["last_end"] = self.now()
        await self.persist()

    async def fail_safe(self):
        if not self.saved.get("snapshot"):
            return
        self.active[HVAC_ZONE] = False
        self.saved["retry"] = self.now()
        try:
            if self.cfg["strategy"] == "gentle":
                # Gentle control has no authority to issue even an emergency mode change.
                await self.release()
            else:
                await self.actuator.command("off", releasing=True)
        except (HomeAssistantError, TimeoutError, OSError):
            self.shared["fault"] = True
            self.manager.save()
            ir.async_create_issue(self.hass, DOMAIN, f"zone_{self.eid}", is_fixable=False, is_persistent=True,
                                  severity=ir.IssueSeverity.ERROR, translation_key="zone_fault",
                                  translation_placeholders={"thermostat": self.eid})
            self.report("fault", "check_thermostat")
        else:
            self.clear_fault()
            self.report("blocked", "safe_stop")
        await self.persist()

    def clear_fault(self):
        self.forget_ownership()
        self.memory["last_end"] = self.now()
        if self.shared.pop("fault", None):
            self.manager.save()
            ir.async_delete_issue(self.hass, DOMAIN, f"zone_{self.eid}")
        self.store.async_delay_save(lambda: self.saved, 1)
