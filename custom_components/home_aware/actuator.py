"""One acknowledged, recoverable thermostat command at a time."""

import asyncio
from dataclasses import dataclass

from homeassistant.components.climate import DATA_COMPONENT, ClimateEntityFeature
from homeassistant.core import Context, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.helpers.temperature import display_temp

from .common import valid, value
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


class Actuator:
    def __init__(self, zone):
        self.zone = zone
        self.context = None
        self.response = asyncio.Event()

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
        zone.saved["observed"] = signature(state)
        zone.saved.pop("pending", None)
        await zone.persist()
        if "snapshot" not in zone.saved:
            raise HandoffError("preempted")
