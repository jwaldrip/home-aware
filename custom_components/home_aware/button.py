"""Release holds without synthesizing room entry."""

from homeassistant.components.button import ButtonEntity

from .entity import RoomEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([Resume(entry.runtime_data, "resume", "Resume automation")])


class Resume(RoomEntity, ButtonEntity):
    async def async_press(self):
        self.room.resume()
