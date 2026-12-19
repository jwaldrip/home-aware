"""One private model per Home Assistant installation. Only local coordinates go to Atlas."""

import asyncio
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
import re
from time import time

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store

from . import spatial
from .atlas_mapping import match_rooms, propose, room_index
from .const import DOMAIN

URL = "/api/home_aware/atlas"
EVENT = "home_aware_atlas_changed"


def empty(revision=0):
    return {"revision": revision, "model": None, "links": [], "membership": {}, "placements": [],
            "active": False, "north_deg": 0, "north_confirmed": False}


def _digest(settings):
    model = settings.get("model")
    return model["splat"]["sha256"] if model and model.get("splat") else None


class Atlas:
    def __init__(self, manager):
        self.manager = manager
        self.hass = manager.hass
        self.store = Store(self.hass, 1, f"{DOMAIN}.atlas", private=True, atomic_writes=True,
                           serialize_in_event_loop=False)
        self.folder = Path(self.hass.config.path(".storage", "home_aware_atlas"))
        self.lock = asyncio.Lock()
        self.settings = empty()
        self.recent = []
        self.last_seen = None
        self.watch = self.pending = self.clock = None
        self.sleep = {}
        self.identifying = False

    async def setup(self):
        self.settings = await self.store.async_load() or empty()
        if not self.hass.config.safe_mode:
            await self.hass.async_add_executor_job(self._prune, _digest(self.settings))
        if "http" in self.hass.config.components:
            from .atlas_api import register
            register(self)
        async_at_started(self.hass, self._started)
        self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self._stop)

    @callback
    def _started(self, hass):
        self.refresh()

    @callback
    def _stop(self, event):
        self._unwatch()
        if self.pending:
            self.pending.cancel()
            self.pending = None

    def refresh(self):
        if self.hass.is_running and not self.hass.is_stopping and self.pending is None:
            self.pending = self.hass.loop.call_soon(self._refresh)

    def _unwatch(self):
        if self.watch:
            self.watch()
            self.watch = None
        if self.clock:
            self.clock()
            self.clock = None

    @callback
    def _tick(self, _now):
        # These fields have no state entity of their own. The card receives
        # ordinary sensor and device changes directly from Home Assistant.
        sleep = {r.area: r.comfort_sleep() for r in self.manager.rooms.values() if not r.closed}
        now = time()
        recent = [row for row in self.recent if 0 <= now - row["at"] <= 900]
        if sleep != self.sleep or len(recent) != len(self.recent):
            self.sleep, self.recent = sleep, recent
            self._notify()

    @callback
    def _refresh(self):
        self.pending = None
        self._unwatch()
        if not self.settings["model"] or not self.manager.rooms:
            return
        rooms, _ = room_index(self.manager)
        self.sleep = {k: v["sleeping"] for k, v in rooms.items()}
        self.clock = async_track_time_interval(self.hass, self._tick, timedelta(seconds=30))
        if self.settings["active"]:
            areas = set(self.settings["membership"].values())
            sensors = {v["occupancy"]: k for k, v in rooms.items() if k in areas and v["occupancy"]}
            if sensors:
                @callback
                def transition(event):
                    old, new = event.data["old_state"], event.data["new_state"]
                    if old and new and old.state == "off" and new.state == "on":
                        self._movement(sensors[event.data["entity_id"]])
                self.watch = async_track_state_change_event(self.hass, sensors.keys(), transition)
        self._notify()

    def _movement(self, area):
        if not self.settings["active"]:
            return
        now = time()
        prior, self.last_seen = self.last_seen, (area, now)
        if not prior or area == prior[0] or not 0 <= now - prior[1] <= 60:
            return
        if path := spatial.open_path(self.manager, prior[0], area):
            self.recent = [{"from": prior[0], "to": area, "via": path[1:-1], "at": now}, *self.recent[:19]]
            self._notify()

    def _notify(self):
        # The event stream is visible to other users. No map or movement data on it.
        self.hass.bus.async_fire(EVENT, {"revision": self.settings["revision"]})

    def payload(self):
        rooms, zones = room_index(self.manager)
        rev = self.settings["revision"]
        scene = f"{URL}/scene.splat?rev={rev}" if _digest(self.settings) else None
        return {**self.settings, "rooms": rooms, "zones": zones, "splat_url": scene,
                "recent": [row for row in self.recent if 0 <= time() - row["at"] <= 900]}

    def _path(self, digest):
        return self.folder / f"{digest}.splat"

    def _prune(self, keep):
        """Remove only our staging file and scenes no longer referenced by the store."""
        if not self.folder.is_dir():
            return
        for path in self.folder.iterdir():
            match = re.fullmatch(r"([a-f0-9]{64})\.splat", path.name)
            if path.name == "incoming" or (match and match[1] != keep):
                path.unlink(missing_ok=True)

    def _stage(self, data, digest):
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = self.folder / "incoming"
        try:
            with temp.open("wb") as file:
                temp.chmod(0o600)
                file.write(data)
            temp.replace(self._path(digest))
        finally:
            temp.unlink(missing_ok=True)

    def read_scene(self, digest):
        data = self._path(digest).read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError("Scene bytes do not match this layout")
        return data

    async def replace(self, model, scene):
        layout = model["layout"]
        mapping = match_rooms(self.hass, layout)
        settings = {**empty(), "model": model, "membership": mapping,
                    "placements": propose(self.manager, model, mapping), "north_deg": model["north_deg"] % 360,
                    "links": [{"id": link["id"], "rooms": link["rooms"], "kind": link["kind"],
                               "enabled": True, "contact": None} for link in layout["openings"]]}
        if scene is not None:
            await self.hass.async_add_executor_job(self._stage, scene, _digest(settings))
        await self.save(settings)

    async def save(self, settings):
        """Called under lock. Publish the new revision only after durable write and readback."""
        old = self.settings
        new = {**settings, "revision": old["revision"] + 1}
        if self.hass.is_stopping:
            raise OSError("Home Assistant is stopping")
        try:
            await self.store.async_save(new)
        except OSError:
            committed = await self.store.async_load() or {}
            await self.hass.async_add_executor_job(self._prune, _digest(committed))
            raise
        committed = await self.store.async_load() or {}
        if committed.get("revision") != new["revision"]:
            await self.hass.async_add_executor_job(self._prune, _digest(committed))
            raise OSError("Layout could not be saved")
        self.settings = new
        self.recent.clear()
        self.last_seen = None
        spatial.changed(self.manager)
        self.refresh()
        if new["model"] is None:
            self._notify()
        if new["model"] is None or _digest(old) != _digest(new):
            await self.hass.async_add_executor_job(self._prune, _digest(new))

    async def remove(self):
        async with self.lock:
            if self.settings["model"]:
                await self.save(empty())
