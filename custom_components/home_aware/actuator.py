"""One acknowledged, recoverable thermostat command at a time."""

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from time import time

from homeassistant.components.climate import DATA_COMPONENT, ClimateEntityFeature
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import Context, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.temperature import display_temp

from .common import authorized_thermostat_call, changes_thermostat, valid, value
from .const import DOMAIN
from .measurements import convert

ACK_SECONDS = 180


class HandoffError(HomeAssistantError):
    """The thermostat did not establish a safe state for the next action."""


def signature(state):
    if not valid(state):
        return None
    return [state.state, value(state.attributes.get("temperature")) if state.state != "off" else None,
            state.attributes.get("preset_mode")]


@dataclass(frozen=True, slots=True)
class Device:
    state: State
    grid: tuple[str, float, float]
    step: float
    precision: float
    actual: float | None


def read_device(hass, eid, now):
    """State targets are rounded in the display unit, device steps are native."""
    platform = hass.data.get(DATA_COMPONENT)
    entity = platform.get_entity(eid) if platform else None
    state = hass.states.get(eid)
    if not valid(state) or now - state.last_reported.timestamp() > 3600 or entity is None:
        return None
    unit = hass.config.units.temperature_unit
    native = entity.native_temperature_unit
    low, high = value(entity.min_temp), value(entity.max_temp)
    step = value(entity.target_temperature_step)
    if (native not in ("°C", "°F") or low is None or high is None or step is None
            or not 0 < step <= high - low or state.attributes.get("temperature_unit", unit) != unit):
        return None
    actual = None
    if state.state in ("heat", "cool"):
        target = value(entity.native_target_temperature)
        if (target is None or not low <= target <= high
                or not state.attributes.get("supported_features", 0) & ClimateEntityFeature.TARGET_TEMPERATURE
                or state.attributes.get("target_temp_low") is not None
                or state.attributes.get("target_temp_high") is not None
                or display_temp(hass, target, native, entity.precision) != value(state.attributes.get("temperature"))):
            return None
        actual = convert(target, native, unit)
    return Device(state, (native, low, high), step, entity.precision, actual)


def matches(command, state):
    if not valid(state) or state.state != command["mode"]:
        return False
    if command["service"] == "set_hvac_mode":
        return True
    return value(state.attributes.get("temperature")) in (command["target"], command["shown"])


class Recovery:
    """Retain an unfinished safety stop even if the zone entry was removed."""

    def __init__(self, manager, eid):
        self.manager, self.eid = manager, eid
        self.hass = manager.hass
        self.shared = manager.data[eid]
        self.attempt = 0
        self.task = None
        self.context = Context()
        self.listeners = (
            async_track_state_change_event(self.hass, (eid,), self.schedule),
            async_track_time_interval(self.hass, self.schedule, timedelta(seconds=180)),
            self.hass.bus.async_listen(EVENT_CALL_SERVICE, self.called),
        )
        self.hass.loop.call_soon(self.schedule, None)

    async def called(self, event):
        if (event.context.id != self.context.id and changes_thermostat(event.data)
                and await authorized_thermostat_call(self.hass, event, self.eid)):
            self.finish()

    def finish(self):
        if self.manager.recoveries.pop(self.eid, None) is not self:
            return
        for cancel in self.listeners:
            cancel()
        if self.task and self.task is not asyncio.current_task():
            self.task.cancel()
        self.shared.pop("fault", None)
        self.shared.pop("recovery", None)
        self.manager.save()
        ir.async_delete_issue(self.hass, DOMAIN, f"zone_{self.eid}")
        if zone := self.manager.controllers.get(self.eid):
            zone.clear_fault()
            zone.schedule()

    @callback
    def schedule(self, _event):
        record = self.shared.get("recovery")
        state = self.hass.states.get(self.eid)
        if not record or not valid(state) or state.attributes.get("restored"):
            return
        if (state.state == "off" or
                (signature(state) != record["observed"] and not (
                    record.get("pending") and matches(record["pending"], state)))):
            # A different state is a new owner's decision, not a retry target.
            self.finish()
            return
        if time() - self.attempt >= 180 and (not self.task or self.task.done()):
            self.attempt = time()
            self.task = self.hass.async_create_task(self.recover(record), eager_start=False)

    async def recover(self, record):
        if self.manager.recoveries.get(self.eid) is not self:
            return
        service, args = "set_hvac_mode", {"hvac_mode": "off"}
        if record["strategy"] == "gentle":
            device = read_device(self.hass, self.eid, time())
            snapshot = record["snapshot"]
            if device is None or device.state.state != snapshot["mode"]:
                return
            target = convert(snapshot["target"], snapshot["unit"], self.hass.config.units.temperature_unit)
            if target == device.actual:
                self.finish()
                return
            service, args = "set_temperature", {"temperature": target}
        self.context = Context()
        try:
            async with asyncio.timeout(30):
                await self.hass.services.async_call("climate", service, {"entity_id": self.eid, **args},
                                                    blocking=True, context=self.context)
        except (HomeAssistantError, TimeoutError, OSError):
            return  # The persistent repair remains open until verified by state.
        self.schedule(None)


class Actuator:
    def __init__(self, zone):
        self.zone = zone
        self.context = None
        self.response = asyncio.Event()
        self.dispatched = False

    def observe(self, old, new):
        """Accept mode or target readback, never use sticky context as sole evidence."""
        if not valid(new) or signature(old) == signature(new):
            return
        zone = self.zone
        pending = zone.saved.get("pending")
        if pending and matches(pending, new):
            self.response.set()
            return
        if signature(new) == zone.saved.get("observed"):
            return
        if valid(old) or zone.saved.get("snapshot"):
            zone.override("thermostat_changed")

    async def command(self, mode, target=None, *, releasing=False):
        zone = self.zone
        hass, eid = zone.hass, zone.eid
        state = hass.states.get(eid)
        if not valid(state) or mode not in state.attributes.get("hvac_modes", ()):
            raise HandoffError("unsupported_or_unavailable")
        service = "set_hvac_mode" if target is None else "set_temperature"
        args = {"hvac_mode": mode} if target is None else {"temperature": target}
        pending = {"service": service, "mode": mode, "before": signature(state), "at": zone.now()}
        if target is not None:
            device = read_device(hass, eid, zone.now())
            if device is None or device.state.state != mode or mode not in ("heat", "cool"):
                raise HandoffError("unsupported_target")
            pending.update(target=target, shown=display_temp(hass, target, hass.config.units.temperature_unit,
                                                           device.precision))
        self.dispatched = False
        zone.saved["pending"] = pending
        await zone.persist()
        if not releasing and mode != "off":
            # Store.async_save logs write failures instead of raising them. Do
            # not take over a thermostat without a recoverable handoff record.
            reader = Store(hass, zone.store.version, zone.store.key, read_only=True)
            saved = await reader.async_load()
            if not saved or saved.get("pending") != pending or not saved.get("snapshot"):
                raise HandoffError("journal_unavailable")
        if zone.saved.get("pending") is not pending:
            raise HandoffError("preempted")
        if not releasing and not zone.can_dispatch(mode, target):
            raise HandoffError("inputs_changed")
        if signature(hass.states.get(eid)) != pending["before"]:
            zone.override("thermostat_changed_during_save")
            raise HandoffError("preempted")
        context = Context()
        self.context = context.id
        self.response.clear()
        self.dispatched = True
        async with asyncio.timeout(30):
            await hass.services.async_call("climate", service, {"entity_id": [eid], **args},
                                           blocking=True, context=context)
        if zone.saved.get("pending") is pending and not matches(pending, hass.states.get(eid)):
            async with asyncio.timeout(ACK_SECONDS):
                await self.response.wait()
        state = hass.states.get(eid)
        if zone.saved.get("pending") is not pending:
            raise HandoffError("preempted")
        if not matches(pending, state):
            raise HandoffError("unconfirmed_command")
        self.dispatched = False
        zone.saved["observed"] = signature(state)
        zone.saved.pop("pending", None)
        await zone.persist()
        if "snapshot" not in zone.saved:
            raise HandoffError("preempted")
