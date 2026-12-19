"""Release holds without synthesizing room entry."""

from homeassistant.components.button import ButtonEntity

from .entity import RoomEntity


async def async_setup_entry(hass, entry, async_add_entities):
    controller = entry.runtime_data
    buttons = [Resume(controller, "resume", "Resume automation")]
    if "area_id" in entry.data and controller.bulbs:
        buttons.append(Dismiss(controller, "dismiss_suggestions", "Clear lighting suggestions"))
    if "purifier" in controller.scopes:
        buttons.append(DismissAir(controller, "dismiss_air_suggestions", "Clear air suggestions"))
    async_add_entities(buttons)


class Dismiss(RoomEntity, ButtonEntity):
    async def async_press(self):
        self.room.corrections.clear()
        self.room.update()


class DismissAir(RoomEntity, ButtonEntity):
    async def async_press(self):
        self.room.filtration.corrections.clear()
        self.room.update()


class Resume(RoomEntity, ButtonEntity):
    async def async_press(self):
        self.room.resume()
