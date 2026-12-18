"""Room occupancy with delayed vacancy and explicit uncertainty."""

from homeassistant.components.binary_sensor import BinarySensorEntity, BinarySensorDeviceClass

from .entity import RoomEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([Occupancy(entry.runtime_data, "occupancy", "Occupancy")])


class Occupancy(RoomEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY

    @property
    def is_on(self):
        return self.room.occupied
