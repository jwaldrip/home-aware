"""Shared identity and subscriptions for room entities."""

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo, DeviceEntryType
from homeassistant.helpers.entity import Entity

from .const import DOMAIN


class RoomEntity(Entity):
    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, room, key, name):
        self.room = room
        self._attr_unique_id = f"{room.entry.entry_id}_{key}"
        self._attr_name = name
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, room.entry.entry_id)}, name=f"Home Aware {room.entry.title}",
            entry_type=DeviceEntryType.SERVICE,
            suggested_area=room.entry.title if "area_id" in room.entry.data else None,
        )

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.room.subscribers.add(self._changed)
        self.async_on_remove(lambda: self.room.subscribers.discard(self._changed))

    @callback
    def _changed(self):
        self.async_write_ha_state()
