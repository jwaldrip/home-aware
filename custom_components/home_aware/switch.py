"""Explicit permission to operate a function in a room."""

from homeassistant.components.switch import SwitchEntity

from .const import HVAC_ZONE
from .entity import RoomEntity


async def async_setup_entry(hass, entry, async_add_entities):
    room = entry.runtime_data
    async_add_entities(Control(room, scope) for scope in room.scopes)


class Control(RoomEntity, SwitchEntity):
    def __init__(self, room, scope):
        label = "HVAC zone" if scope == HVAC_ZONE else scope.capitalize()
        super().__init__(room, scope + "_control", label + " control")
        self.scope = scope

    @property
    def is_on(self):
        return self.room.active.get(self.scope, False)

    async def async_turn_on(self, **kwargs):
        await self.room.enable(self.scope, True)

    async def async_turn_off(self, **kwargs):
        await self.room.enable(self.scope, False)
