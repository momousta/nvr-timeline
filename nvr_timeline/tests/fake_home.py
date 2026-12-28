"""A Home Assistant made of code: a Ring doorbell that is there twice (its own Ring integration, and Ring-MQTT), and two phones."""

from __future__ import annotations

import asyncio

from aiohttp import web

NUMBER = "0123456789ab"
DOOR = "camera.front_door_live_view"
PICTURE = b"\xff\xd8a picture\xff\xd9"


def device(id: str, *identifiers, **more) -> dict:
    return {"id": id, "identifiers": [list(i) for i in identifiers], "name": more.pop("name", id), "name_by_user": None, **more}


def entity(entity_id: str, device_id: str, platform: str, unique_id: str = "", kind: str | None = None) -> dict:
    return {"entity_id": entity_id, "device_id": device_id, "platform": platform, "unique_id": unique_id, "original_device_class": kind, "device_class": None, "disabled_by": None, "original_name": None, "name": None}


class FakeHome:
    slug = "ab12cd34_nvr_timeline"

    def __init__(self) -> None:
        self.devices = [
            device("ring1", ("ring", NUMBER), name="Front Door", manufacturer="Ring"), device("mqtt1", ("mqtt", NUMBER), name="Front Door", manufacturer="Ring"),
            device("mqtt2", ("mqtt", "ffffffffffff"), name="Yard", manufacturer="Ring"),
            device("p1", ("mobile_app", "x"), name="Ann's Pixel 9"), device("p2", ("mobile_app", "y"), name="Tablet"),
        ]  # fmt: skip
        self.entities = [
            entity(DOOR, "ring1", "ring", "1-live_view"), entity("event.front_door_ding", "ring1", "ring", "1-ding", "doorbell"), entity("event.front_door_motion", "ring1", "ring", "1-motion", "motion"),
            entity("binary_sensor.front_door_ding", "mqtt1", "mqtt", f"{NUMBER}_ding", "occupancy"), entity("binary_sensor.front_door_motion", "mqtt1", "mqtt", f"{NUMBER}_motion", "motion"),
            entity("camera.front_door_snapshot", "mqtt1", "mqtt", f"{NUMBER}_snapshot"), entity("sensor.front_door_info", "mqtt1", "mqtt", f"{NUMBER}_info", "timestamp"),
            entity("sensor.front_door_battery", "mqtt1", "mqtt", f"{NUMBER}_battery", "battery"), entity("binary_sensor.yard_motion", "mqtt2", "mqtt", "ffffffffffff_motion", "motion"),
        ]  # fmt: skip
        self.states = {
            "event.front_door_ding": ("unknown", {}), "event.front_door_motion": ("unknown", {}), "binary_sensor.front_door_ding": ("off", {"lastDing": 1}),
            "binary_sensor.front_door_motion": ("off", {}), "camera.front_door_snapshot": ("idle", {"timestamp": 100, "type": "interval"}),
            "sensor.front_door_info": ("2026-12-26T00:00:00+00:00", {"stream_Source": f"rtsp://ring:8554/{NUMBER}_live"}), "sensor.front_door_battery": ("100", {}),
        }  # fmt: skip
        self.services = {"notify": {"notify": {}, "mobile_app_ann_s_pixel_9": {}, "mobile_app_tablet": {}}}
        self.users = [{"id": "owner", "is_owner": True, "is_active": True, "group_ids": ["system-admin"]}, {"id": "ann", "is_owner": False, "is_active": True, "group_ids": ["system-admin"]},
                      {"id": "kid", "is_owner": False, "is_active": True, "group_ids": ["system-users"]}]  # fmt: skip
        self.flows: list[dict] = []  # what it has discovered
        self.options: dict = {"keep_days": 14}  # this app's, as its Configuration tab has them now
        self.kept: dict = {}  # what it kept of them
        self.keeps_nothing = False
        self.called: list[tuple[str, dict]] = []
        self.answer: dict | None = None  # what its AI says; None: that it can't
        self.asked: list[dict] = []  # what that was asked
        self.thinks = None  # what it waits for before it answers
        self.token = "t"
        self.breaks_at: list[str] = []  # it hangs up at these questions, once ("": before it says a word)
        self._pages: list[tuple[web.WebSocketResponse, dict]] = []
        self.app = web.Application()
        self.app.router.add_get("/core/websocket", self._ws)
        self.app.router.add_get("/addons/self/info", self._info)
        self.app.router.add_post("/addons/self/options", self._options)
        self.app.router.add_get("/core/api/camera_proxy/{entity}", self._picture)

    async def _info(self, _request: web.Request) -> web.Response:
        return web.json_response({"data": {"slug": self.slug, "options": self.options}})

    async def _options(self, request: web.Request) -> web.Response:
        if self.keeps_nothing:
            return web.Response(status=400, text=f"Invalid options: {await request.text()}")
        self.body = await request.json()
        self.kept = self.body["options"]
        return web.json_response({"result": "ok"})

    async def _picture(self, request: web.Request) -> web.Response:
        return web.Response(body=PICTURE, content_type="image/jpeg") if request.match_info["entity"] in self.states else web.Response(status=404)

    async def _ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        if await self._broke(ws, ""):
            return ws
        await ws.send_json({"type": "auth_required"})
        login = await ws.receive_json()
        if await self._broke(ws, "auth"):
            return ws
        if self.token is not None and login["access_token"] != self.token:
            await ws.send_json({"type": "auth_invalid"})
            await ws.close()
            return ws
        await ws.send_json({"type": "auth_ok"})
        watching: dict[int, set[str]] = {}
        self._pages.append((ws, watching))
        async for m in ws:
            d = m.json()
            kind, result = d["type"], None
            if await self._broke(ws, kind):
                break
            if kind == "config/device_registry/list":
                result = self.devices
            elif kind == "config/entity_registry/list":  # (what kind of sensor one is, it only tells about single ones)
                result = [{k: v for k, v in e.items() if not k.endswith("device_class")} for e in self.entities]
            elif kind == "config/entity_registry/get_entries":
                result = {i: next((e for e in self.entities if e["entity_id"] == i), None) for i in d["entity_ids"]}
            elif kind == "config/auth/list":
                result = self.users
            elif kind == "config_entries/flow/progress":
                result = self.flows
            elif kind == "get_services":
                result = self.services
            elif kind == "call_service" and d["domain"] == "ai_task":
                asyncio.create_task(self._look(ws, d))
                continue
            elif kind == "call_service":
                assert d["domain"] == "notify"
                self.called.append((d["service"], d["service_data"]))
            elif kind == "subscribe_events":
                watching[d["id"]] = {d["event_type"]}
            elif kind == "unsubscribe_events":
                watching.pop(d["subscription"])
            elif kind == "subscribe_entities":
                watching[d["id"]] = set(d["entity_ids"])
            elif kind == "subscribe_trigger":
                watching[d["id"]] = {(t["event_type"], t["event_data"]["action"]) for t in d["trigger"]}
            await ws.send_json({"id": d["id"], "type": "result", "success": True, "result": result})
            if kind == "subscribe_entities":
                await ws.send_json({"id": d["id"], "type": "event", "event": {"a": {e: {"s": s, "a": a} for e, (s, a) in self.states.items() if e in d["entity_ids"]}}})
        self._pages.remove((ws, watching))
        return ws

    async def _look(self, ws: web.WebSocketResponse, d: dict) -> None:
        """Its AI, at a picture."""
        self.asked.append(d["service_data"])
        if self.thinks:
            await self.thinks(d)
        said = {"success": True, "result": {"response": {"data": self.answer} if d["return_response"] else None}}
        if self.answer is None:
            said = {"success": False, "error": {"code": "home_assistant_error", "message": "The limit for today is reached"}}
        await ws.send_json({"id": d["id"], "type": "result", **said})

    async def _broke(self, ws: web.WebSocketResponse, at: str) -> bool:
        if at not in self.breaks_at:
            return False
        self.breaks_at.remove(at)
        await ws.close()
        return True

    async def set(self, entity_id: str, state: str, **attributes) -> None:
        self.states[entity_id] = (state, {**self.states[entity_id][1], **attributes})
        for ws, watching in self._pages:
            for n, what in watching.items():
                if entity_id in what:
                    await ws.send_json({"id": n, "type": "event", "event": {"c": {entity_id: {"+": {"s": state, "a": attributes}}}}})
        await asyncio.sleep(0.02)

    async def registry_changed(self) -> None:
        await self._event("entity_registry_updated", {})

    async def press(self, action: str) -> None:
        """A button of a message, on a phone. Only who asked for this one is told."""
        kind = "mobile_app_notification_action"
        for ws, watching in self._pages:
            for n, what in watching.items():
                if (kind, action) in what:
                    await ws.send_json({"id": n, "type": "event", "event": {"variables": {"trigger": {"platform": "event", "event": {"event_type": kind, "data": {"action": action}}}}}})

    def listens_to(self) -> set[str]:
        """The buttons somebody asked for."""
        return {w[1] for _, watching in self._pages for what in watching.values() for w in what if isinstance(w, tuple)}

    async def _event(self, kind: str, data: dict) -> None:
        for ws, watching in self._pages:
            for n, what in watching.items():
                if kind in what:
                    await ws.send_json({"id": n, "type": "event", "event": {"event_type": kind, "data": data}})

    async def hang_up(self) -> None:
        for ws, _ in list(self._pages):
            await ws.close()
