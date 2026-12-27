"""Home Assistant, as this app sees it: one websocket for the registries, the few states it cares about, and services.

It comes back by itself, and nothing else here stops working while Home Assistant is away: the cameras of the recorder don't
need it. (Outside of Home Assistant, in a test for example, there is no token, and then no connection either.)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Callable
from urllib.parse import urlsplit

import aiohttp

_LOGGER = logging.getLogger("nvr_timeline.home")
TOKEN = os.environ.get("SUPERVISOR_TOKEN", "")
SUPERVISOR = os.environ.get("NT_SUPERVISOR", "http://supervisor")
AGAIN_S = (2, 5, 10, 30)
ANSWER_S = 15.0
SETTLE_S = 2.0  # a change of the registries seldom comes alone
ACTION = "mobile_app_notification_action"


class HomeError(Exception):
    """Home Assistant is away, or said no."""


class Home:
    def __init__(self) -> None:
        self.connected = False
        self.slug = ""  # this app's name there: its page is at /app/<slug>
        self.devices: dict[str, dict] = {}
        self.entities: dict[str, dict] = {}
        self.states: dict[str, dict] = {}  # only of what is watched: {"s": state, "a": attributes}
        self.phones: list[dict] = []  # {"id": "mobile_app_...", "name"}: the phones that can be called
        self.on_state: list[Callable[[str, dict, dict], None]] = []  # (entity, before, after): something changed
        self.on_registry: list[Callable[[], None]] = []  # devices or entities did
        self.on_action: list[Callable[[str], None]] = []  # a button of a message was pressed on a phone
        self._watched: frozenset[str] = frozenset()
        self._watch_id = 0
        self._buttons: tuple[str, ...] = ()
        self._buttons_id = 0
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._session: aiohttp.ClientSession | None = None
        self._waiting: dict[int, asyncio.Future] = {}
        self._n = 0
        self._tasks: set[asyncio.Task] = set()
        self._soon: asyncio.Task | None = None

    async def start(self) -> None:
        if TOKEN:
            self._session = aiohttp.ClientSession(headers={"Authorization": f"Bearer {TOKEN}"}, timeout=aiohttp.ClientTimeout(total=30))
            self._go(self._run())

    async def close(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._session:
            await self._session.close()

    def _go(self, work) -> asyncio.Task:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # ── the connection ──
    async def _run(self) -> None:
        tries = 0
        while True:
            try:
                async with self._session.ws_connect(f"{SUPERVISOR}/core/websocket", max_msg_size=0, heartbeat=30) as ws:
                    await self._login(ws)
                    self._ws, self._watch_id = ws, 0
                    ready = self._go(self._ready())
                    async for m in ws:
                        if m.type == aiohttp.WSMsgType.TEXT:
                            self._hear(json.loads(m.data))
                            tries = 0 if self.connected else tries
                    ready.cancel()
            except Exception as err:  # noqa: BLE001  (whatever it was: this has to come back, or nobody hears the doorbell)
                _LOGGER.debug("Home Assistant: %s: %s", type(err).__name__, err)
            finally:
                if self.connected:
                    _LOGGER.info("Home Assistant is away")
                self.connected, self._ws = False, None
                for f in self._waiting.values():
                    f.done() or f.set_exception(HomeError("Home Assistant went away"))
                self._waiting.clear()
            await asyncio.sleep(AGAIN_S[min(tries, len(AGAIN_S) - 1)])
            tries += 1

    async def _login(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        await ws.receive_json(timeout=ANSWER_S)  # auth_required
        await ws.send_json({"type": "auth", "access_token": TOKEN})
        if (await ws.receive_json(timeout=ANSWER_S)).get("type") != "auth_ok":
            raise HomeError("the login was refused")

    async def _ready(self) -> None:
        try:
            if not self.slug:
                self.slug = await self._own_name()
            for kind in ("device_registry_updated", "entity_registry_updated"):
                await self.ask({"type": "subscribe_events", "event_type": kind})
            await self._registries()
            await self._watch()
            self._buttons_id = 0
            await self._listen()
            self.connected = True
            _LOGGER.info("Connected to Home Assistant")
            self._tell(self.on_registry)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Home Assistant: %s: %s", type(err).__name__, err)
            if self._ws:
                await self._ws.close()

    async def _own_name(self) -> str:
        try:
            async with self._session.get(f"{SUPERVISOR}/addons/self/info") as r:
                return str((await r.json())["data"]["slug"])
        except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, TypeError, ValueError):
            raise HomeError("the Supervisor doesn't say what this app is called") from None

    async def ask(self, message: dict) -> object:
        """-> its result. Raises HomeError."""
        if self._ws is None:
            raise HomeError("Home Assistant is away")
        self._n += 1
        n, answer = self._n, asyncio.get_running_loop().create_future()
        self._waiting[n] = answer
        try:
            await self._ws.send_json({"id": n, **message})
            return await asyncio.wait_for(answer, ANSWER_S)
        except (asyncio.TimeoutError, ConnectionError):
            raise HomeError(f"no answer to {message['type']}") from None
        finally:
            self._waiting.pop(n, None)

    def _hear(self, m: dict) -> None:
        answer = self._waiting.get(m.get("id"))
        if m.get("type") == "result" and answer and not answer.done():
            if m.get("success"):
                answer.set_result(m.get("result"))
            else:
                answer.set_exception(HomeError(str((m.get("error") or {}).get("message") or "it refused")))
        elif m.get("type") == "event" and m.get("id") == self._watch_id:
            self._states(m["event"])
        elif m.get("type") == "event" and m.get("id") == self._buttons_id:
            self._tell(self.on_action, str(m["event"]["variables"]["trigger"]["event"]["data"]["action"]))
        elif m.get("type") == "event" and "event_type" in m["event"] and not (self._soon and not self._soon.done()):
            self._soon = self._go(self._again())

    # ── devices, entities, phones ──
    async def _registries(self) -> None:
        self.devices = {d["id"]: d for d in await self.ask({"type": "config/device_registry/list"})}
        entities = {e["entity_id"]: e for e in await self.ask({"type": "config/entity_registry/list"})}
        # What kind of sensor one is, it only says when asked for that one: those of devices with a camera are enough.
        seeing = {e["device_id"] for i, e in entities.items() if i.startswith("camera.") and e["device_id"]}
        theirs = [i for i, e in entities.items() if e["device_id"] in seeing and i.split(".")[0] in ("event", "binary_sensor", "sensor")]
        if theirs:
            entities.update({i: e for i, e in (await self.ask({"type": "config/entity_registry/get_entries", "entity_ids": theirs})).items() if e})
        self.entities = entities
        services = (await self.ask({"type": "get_services"})).get("notify") or {}
        names = {f"mobile_app_{_slug(n)}": n for d in self.devices.values() if any(i[0] == "mobile_app" for i in d["identifiers"]) for n in (d.get("name"),) if n}
        self.phones = sorted(({"id": s, "name": names.get(s) or s[11:].replace("_", " ").capitalize()} for s in services if s.startswith("mobile_app_")), key=lambda p: p["name"].lower())

    async def _again(self) -> None:
        await asyncio.sleep(SETTLE_S)
        try:
            await self._registries()
        except HomeError as err:
            _LOGGER.debug("The registries: %s", err)
            return
        self._tell(self.on_registry)

    # ── states ──
    async def watch(self, entities) -> None:
        """These and no others from now on."""
        entities = frozenset(e for e in entities if e)
        if entities != self._watched:
            self._watched = entities
            if self.connected:
                await self._watch()

    async def _watch(self) -> None:
        old, self._watch_id = self._watch_id, 0
        if old:
            await self.ask({"type": "unsubscribe_events", "subscription": old})
        self.states = {}
        if self._watched:
            self._watch_id = self._n + 1  # (the first states come right behind the answer)
            await self.ask({"type": "subscribe_entities", "entity_ids": sorted(self._watched)})

    # ── buttons of our messages ──
    async def hear(self, buttons: list[str]) -> None:
        """These buttons of a message, pressed on any phone. Home Assistant tells of no others."""
        if tuple(sorted(buttons)) != self._buttons:
            self._buttons = tuple(sorted(buttons))
            if self.connected:
                await self._listen()

    async def _listen(self) -> None:
        old, self._buttons_id = self._buttons_id, 0
        if old:
            await self.ask({"type": "unsubscribe_events", "subscription": old})
        if self._buttons:
            self._buttons_id = self._n + 1
            await self.ask({"type": "subscribe_trigger", "trigger": [{"trigger": "event", "event_type": ACTION, "event_data": {"action": b}} for b in self._buttons]})

    def _states(self, event: dict) -> None:
        for e, s in (event.get("a") or {}).items():
            self.states[e] = {"s": s.get("s"), "a": s.get("a") or {}}
            self._tell(self.on_state, e, {"s": "unavailable", "a": {}}, self.states[e])  # (as if it had just come: no ring)
        for e, change in (event.get("c") or {}).items():
            before, plus = self.states.get(e), change.get("+") or {}
            if before is None:
                continue
            gone = set((change.get("-") or {}).get("a") or ())
            after = {"s": plus.get("s", before["s"]), "a": {**{k: v for k, v in before["a"].items() if k not in gone}, **(plus.get("a") or {})}}
            self.states[e] = after
            self._tell(self.on_state, e, before, after)
        for e in event.get("r") or ():
            self.states.pop(e, None)

    def _tell(self, listeners: list, *what) -> None:
        for listener in listeners:
            try:
                listener(*what)
            except Exception:  # noqa: BLE001  (one part's mistake is not the connection's)
                _LOGGER.exception("What changed in Home Assistant wasn't understood")

    # ── the first start (first.py) ──
    async def is_admin(self, user: str) -> bool:
        return any(u["id"] == user and (u["is_owner"] or u["is_active"] and "system-admin" in u["group_ids"]) for u in await self.ask({"type": "config/auth/list"}))

    async def recorders(self) -> list[dict]:
        """Those it knows."""
        return _recorders(list(self.devices.values()), await self.ask({"type": "config_entries/flow/progress"}))

    async def options(self) -> dict:
        """This app's own, as its Configuration tab has them now."""
        if self._session is None:
            raise HomeError("Home Assistant is away")
        try:
            async with self._session.get(f"{SUPERVISOR}/addons/self/info") as r:
                return dict((await r.json())["data"]["options"])
        except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, TypeError, ValueError) as err:
            raise HomeError(f"no answer from the Supervisor ({type(err).__name__})") from None

    async def keep(self, new: dict, without: tuple[str, ...] = ()) -> None:
        """These of them. The others stay, but for those in `without`."""
        options = {**{k: v for k, v in (await self.options()).items() if k not in without}, **new}
        try:
            async with self._session.post(f"{SUPERVISOR}/addons/self/options", json={"options": options}) as r:
                if r.status != 200:
                    raise HomeError(f"the Supervisor answered {r.status}")  # (its words may hold the password)
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise HomeError(f"no answer from the Supervisor ({type(err).__name__})") from None

    # ── what it does for us ──
    async def call(self, domain: str, service: str, data: dict) -> None:
        await self.ask({"type": "call_service", "domain": domain, "service": service, "service_data": data})

    async def push(self, phones: list[str], message: dict) -> None:
        """A message to these phones, all at once. One that can't be reached keeps nobody else from getting it."""
        there = [p["id"] for p in self.phones if p["id"] in phones]
        for phone, answer in zip(there, await asyncio.gather(*(self.call("notify", p, message) for p in there), return_exceptions=True), strict=True):
            if isinstance(answer, HomeError):
                _LOGGER.warning("%s wasn't told: %s", phone, answer)
            elif isinstance(answer, BaseException):
                raise answer

    def attribute(self, entity: str, name: str) -> object:
        """Of an entity that is watched; None: it has none, or isn't there."""
        return (self.states.get(entity) or {"a": {}})["a"].get(name)

    async def still(self, camera: str) -> bytes:
        """A camera entity's picture."""
        if self._session is None:
            raise HomeError("Home Assistant is away")
        try:
            async with self._session.get(f"{SUPERVISOR}/core/api/camera_proxy/{camera}") as r:
                if r.status != 200:
                    raise HomeError(f"no picture of {camera} ({r.status})")
                return await r.read()
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise HomeError(f"no picture of {camera}") from None


def _recorders(devices: list[dict], flows: list[dict]) -> list[dict]:
    """[{"name", "address"}]: a Reolink device that has others behind it, or one that was only discovered."""
    behind = {d.get("via_device_id") for d in devices}
    found = {}
    for d in devices:
        if any(i[0] == "reolink" for i in d["identifiers"]) and d["id"] in behind and (host := urlsplit(d.get("configuration_url") or "").hostname):
            found[host] = d.get("name_by_user") or d.get("name") or d.get("model") or "Reolink"
    for f in flows:
        seen = (f.get("context") or {}).get("title_placeholders") or {}
        if f.get("handler") == "reolink" and seen.get("ip_address"):
            found.setdefault(str(seen["ip_address"]), str(seen.get("hostname") or "Reolink"))
    return [{"name": n, "address": a} for a, n in found.items()]


def _slug(name: str) -> str:
    """As Home Assistant makes a service's name of a phone's."""
    out = "".join(c if c.isalnum() else "_" for c in name.lower())
    while "__" in out:
        out = out.replace("__", "_")
    return out.strip("_")
