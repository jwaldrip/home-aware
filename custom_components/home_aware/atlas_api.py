"""Atlas transfers use the current HA user's authenticated session, never static hosting."""

import asyncio
from functools import wraps
from time import monotonic

from aiohttp import web

from homeassistant.components.http import KEY_HASS_USER, HomeAssistantView
from homeassistant.const import EVENT_CALL_SERVICE, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Context, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event, async_track_state_report_event

from .atlas import URL, _digest, empty
from .atlas_mapping import propose, validate_edit, validate_membership
from .atlas_model import decode, unpack
from .common import service_targets
from .const import DOMAIN, LIGHTING
from .lighting import safe_targets

_PRIVATE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
_IDENTIFY_SECONDS = 2
_TURN_ON_TIMEOUT = 4
_LATE_READBACK = 6


def _admin(func):
    @wraps(func)
    async def handle(self, request):
        user = request.get(KEY_HASS_USER)
        if not user or not user.is_active or not user.is_admin:
            return self.error("Administrator access required", 403)
        if not self.atlas.manager.rooms:
            return self.error("Configure a Home Aware room first", 409)
        try:
            return await func(self, request)
        except (ValueError, RecursionError, UnicodeError):
            return self.error("Invalid atlas or mapping. Check rooms, entity IDs, contacts and coordinates.", 400)
        except OSError:
            return self.error("Private layout storage is unavailable", 503)
    return handle


async def _body(request):
    if request.content_type != "application/json":
        raise ValueError("Expected JSON")
    data = decode(await request.read())
    if not isinstance(data, dict):
        raise ValueError("Expected an object")
    return data


class PrivateView(HomeAssistantView):
    max_body_size = 2 * 1024 * 1024

    def __init__(self, atlas):
        self.atlas = atlas

    def error(self, message, status):
        return self.json({"error": message}, status, headers=_PRIVATE)

    def conflict(self):
        return self.error("The layout changed. Reload it before saving.", 409)

    def current(self, revision):
        return type(revision) is int and revision == self.atlas.settings["revision"]

    def response(self):
        return self.json(self.atlas.payload(), headers=_PRIVATE)


class Layout(PrivateView):
    url = URL
    name = "api:home_aware:atlas"
    max_body_size = 16 * 1024 * 1024

    @_admin
    async def get(self, request):
        return self.response()

    @_admin
    async def post(self, request):
        if request.content_type != "application/octet-stream":
            return self.error("Import a .haatlas file", 415)
        revision = int(request.query.get("rev", "-1"))
        raw = await request.read()
        async with self.atlas.lock:
            if not self.current(revision):
                return self.conflict()
            model, scene = await self.atlas.hass.async_add_executor_job(unpack, raw)
            if not self.atlas.manager.rooms:
                return self.error("Configure a Home Aware room first", 409)
            await self.atlas.replace(model, scene)
            return self.response()

    @_admin
    async def put(self, request):
        body = await _body(request)
        async with self.atlas.lock:
            if not self.current(body.get("revision")):
                return self.conflict()
            if not (model := self.atlas.settings["model"]):
                return self.error("Import a layout first", 409)
            await self.atlas.save(validate_edit(self.atlas.hass, model, body))
            return self.response()

    @_admin
    async def delete(self, request):
        async with self.atlas.lock:
            if not self.current(int(request.query.get("rev", "-1"))):
                return self.conflict()
            await self.atlas.save(empty())
            return self.response()


class Proposal(PrivateView):
    url = URL + "/propose"
    name = "api:home_aware:atlas:propose"

    @_admin
    async def post(self, request):
        body = await _body(request)
        if not self.current(body.get("revision")):
            return self.conflict()
        if not (model := self.atlas.settings["model"]):
            return self.error("Import a layout first", 409)
        membership = validate_membership(self.atlas.hass, model["layout"], body.get("membership"))
        return self.json({"placements": propose(self.atlas.manager, model, membership)}, headers=_PRIVATE)


class Scene(PrivateView):
    url = URL + "/scene.splat"
    name = "api:home_aware:atlas:scene"

    @_admin
    async def get(self, request):
        rev = int(request.query.get("rev", "-1"))
        if not self.current(rev):
            return self.conflict()
        if not (digest := _digest(self.atlas.settings)):
            return self.error("No photographic scene", 404)
        data = await self.atlas.hass.async_add_executor_job(self.atlas.read_scene, digest)
        if not self.current(rev):
            return self.conflict()
        return web.Response(body=data, content_type="application/octet-stream", headers=_PRIVATE)


class Identify(PrivateView):
    """A deliberate single-light signal under the requesting administrator's identity."""

    url = URL + "/identify"
    name = "api:home_aware:atlas:identify"
    max_body_size = 1024
    next_start = 0.0

    def eligible(self, eid):
        hass = self.atlas.hass
        state = hass.states.get(eid)
        if not state or state.state != "off" or state.attributes.get("restored"):
            return False
        entry = er.async_get(hass).async_get(eid)
        if entry and entry.platform == "group":
            return False
        for other in hass.config_entries.async_entries(DOMAIN):
            if eid in other.options.get("protected", ()):
                return False
        for room in self.atlas.manager.rooms.values():
            if eid in room.bulbs and not room.closed:
                return (room.comfort_sleep() is False and not room.held(LIGHTING)
                        and not room.jobs.keys() & {LIGHTING, "wake"}
                        and not safe_targets(hass, room.cfg, room.bulbs))
        return False

    @_admin
    async def post(self, request):
        body = await _body(request)
        eid = body.get("entity_id")
        if set(body) != {"entity_id"} or not isinstance(eid, str) or not eid.startswith("light."):
            return self.error("Select one light", 400)
        if self.atlas.identifying or monotonic() < self.next_start:
            return self.error("A light identification is already in progress", 409)
        if not self.eligible(eid):
            return self.error("Choose an off, available, unheld individual room light while awake", 409)
        self.atlas.identifying = True
        task = self.atlas.hass.async_create_task(self._pulse(eid, self.context(request)))
        try:
            await asyncio.shield(task)
        except (HomeAssistantError, TimeoutError):
            return self.error("Light did not confirm. Check it directly before continuing.", 409)
        return self.json({"started": True}, 202, headers=_PRIVATE)

    async def _pulse(self, eid, ctx):
        hass = self.atlas.hass
        stop, seen = asyncio.Event(), asyncio.Event()
        external = False
        interventions = set()

        @callback
        def called(event):
            # Core announces calls before permission checks and execution.
            # Wait for feedback before treating a request as a manual takeover.
            if (event.context.id != ctx.id and event.data["domain"] in ("light", "scene", "homeassistant")
                    and eid in service_targets(hass, event.data)):
                interventions.add(event.context.id)

        @callback
        def repeated(event):
            nonlocal external
            # A successful command can report the exact same state. In this
            # case Core carries its context on the event, not the state.
            if event.context.id in interventions:
                external = True
                stop.set()
                seen.set()

        @callback
        def changed(event):
            nonlocal external
            state = event.data["new_state"]
            if not state or state.state != "on" or state.context.id != ctx.id:
                external = True
                stop.set()
            seen.set()

        @callback
        def stopping(event):
            stop.set()
            seen.set()

        listeners = [hass.bus.async_listen(EVENT_CALL_SERVICE, called),
                     async_track_state_change_event(hass, (eid,), changed),
                     async_track_state_report_event(hass, (eid,), repeated),
                     hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stopping)]
        try:
            if not self.eligible(eid):
                raise HomeAssistantError("Light changed during identification")
            try:
                async with asyncio.timeout(_TURN_ON_TIMEOUT):
                    await hass.services.async_call("light", "turn_on", {"entity_id": eid}, context=ctx, blocking=True)
                    await seen.wait()
            except (HomeAssistantError, TimeoutError):
                # A device may have accepted the command before a timeout.
                # Keep ownership and cleanup armed, but never claim success.
                if not seen.is_set():
                    async with asyncio.timeout(_LATE_READBACK):
                        await seen.wait()
                raise
            try:
                async with asyncio.timeout(_IDENTIFY_SECONDS):
                    await stop.wait()
            except TimeoutError:
                pass
            if external or hass.is_stopping:
                raise HomeAssistantError("Light identification interrupted")
        finally:
            try:
                state = hass.states.get(eid)
                if not external and state and state.state == "on" and state.context.id == ctx.id:
                    async with asyncio.timeout(4):
                        await hass.services.async_call("light", "turn_off", {"entity_id": eid},
                                                      context=Context(user_id=ctx.user_id), blocking=True)
                    if not hass.states.is_state(eid, "off"):
                        raise HomeAssistantError("Light did not confirm off")
            finally:
                for cancel in listeners:
                    cancel()
                self.atlas.identifying = False
                self.next_start = monotonic() + 1


def register(atlas):
    for cls in (Layout, Proposal, Scene, Identify):
        atlas.hass.http.register_view(cls(atlas))
