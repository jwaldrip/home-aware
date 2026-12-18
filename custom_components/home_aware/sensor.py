"""Expose the last decision and its proposed service arguments."""

from homeassistant.components.sensor import SensorEntity

from .entity import RoomEntity


async def async_setup_entry(hass, entry, async_add_entities):
    room = entry.runtime_data
    async_add_entities(Decision(room, scope) for scope in room.scopes)


class Decision(RoomEntity, SensorEntity):
    def __init__(self, room, scope):
        super().__init__(room, scope + "_decision", scope.capitalize() + " decision")
        self.scope = scope

    @property
    def native_value(self):
        return self.room.decisions.get(self.scope, ("idle", {}))[0]

    @property
    def extra_state_attributes(self):
        return {"control_enabled": self.room.active.get(self.scope, False),
                **self.room.decisions.get(self.scope, ("idle", {}))[1]}
