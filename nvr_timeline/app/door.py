"""The way to Home Assistant, and the only program here that has it.

An app that may use Home Assistant's API gets an administrator's key: with it, it could open, switch and disarm everything. Nearly all of
this app reads what comes from outside: video, a recorder's answers, whatever a browser sends. If somebody ever broke into it there, that
key must not lie beside it. So this small program is the first that runs. It keeps the key, starts the app itself (main.py) without it, and
passes on only what is named here (`let`):

- the lists of devices, entities and services, and of what Home Assistant has discovered
- what a sensor, an event or a camera says, when it is asked for by name
- a camera's picture
- a message to a phone: a title and one of our texts (`TEXTS`), which opens this app's own page and nothing else
- one question to an AI, always the same, about one of this app's own pictures: who is that?
- whether a user is an administrator
- this app's own options, of which only the recorder's address and login can be changed (`LOGIN`)

None of that opens, switches or disarms anything. The rest is refused, and the log says so.

The two are kept apart: the app can't look into this program (apparmor.txt, and PR_SET_DUMPABLE below), and can't call the Supervisor by its Unix
socket, where nobody is asked for a key (sealed.py). So they talk over 127.0.0.1, which is only this container's.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import json
import logging
import os
import re
import signal
import sys
from pathlib import Path

import aiohttp
from aiohttp import web

_LOGGER = logging.getLogger("nvr_timeline.door")
KEY = os.environ.get("SUPERVISOR_TOKEN", "")
SUPERVISOR = "http://supervisor"
SOCKET = os.environ.get("SUPERVISOR_SOCKET", "")  # a newer Supervisor listens here too, and knows by it which app is asking
APP = str(Path(__file__).with_name("main.py"))
ANSWER_S = 15.0
PR_SET_DUMPABLE = 4
GONE = (aiohttp.ClientError, asyncio.TimeoutError, OSError, KeyError, TypeError, ValueError)  # no answer, or none that makes sense

LISTS = ("config/device_registry/list", "config/entity_registry/list", "config_entries/flow/progress", "get_services")
CHANGES = ("device_registry_updated", "entity_registry_updated")
ANY = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
HEARD = re.compile(r"(binary_sensor|camera|event|sensor)\.[a-z0-9_]+")
CAMERA = re.compile(r"camera\.[a-z0-9_]+")
AI = re.compile(r"ai_task\.[a-z0-9_]+")
PHONE = re.compile(r"mobile_app_[a-z0-9_]+")
BUTTON = re.compile(r"NVR_TIMELINE_SNOOZE:[a-z0-9_.]+")  # of our messages (alerts.py)
PRESSED = "mobile_app_notification_action"
OURS = re.compile(r"[0-9a-f]{16}\.(gif|jpg)")  # the pictures of our messages (shots.py)
TAG = re.compile(r"nvr-timeline-[\w.-]+")
RANG, TRIED = "Somebody is at the door.", "This is only a try: nobody rang."
LAST = "The last alert for today: a phone takes 500 messages a day, and the rest is kept for the doorbell and your alarms."
TEXTS = ("", RANG, TRIED, LAST)  # no others: a phone's app takes commands in the place of a text
LOGIN = {"address", "username", "password", "https", "port"}
# What a message may have besides its links and its picture.
FIXED = {
    "alert_once": (True,), "channel": ("Cameras", "Doorbell"), "group": ("nvr-timeline",), "importance": ("high",), "notification_icon": ("mdi:cctv", "mdi:doorbell-video"),
    "priority": ("high",), "push": ({"interruption-level": "passive", "sound": "none"}, {"interruption-level": "time-sensitive"}), "ttl": (0,),
}  # fmt: skip

ASK = """This photo is from a security camera at a home, taken when it saw somebody. Say who came by, in the terms asked for.
Use only what is clearly visible. Never guess a name, an identity, race, ethnicity, nationality or religion.
If only a part of somebody is visible (just the legs, for example), set who to "Unclear" rather than guessing.
If there are several people, who and role are about the one nearest the camera.
A delivery driver wears a uniform or a vest, or carries a parcel from a marked van. Name the company only when its logo or branding is
visible (Amazon, UPS, FedEx, USPS, DHL, ...).
If nobody is visible, set who to "No person"."""


def _choice(about: str, *options: str) -> dict:
    return {"description": about, "required": True, "selector": {"select": {"options": list(options)}}}


SHAPE = {
    "who": _choice("The person nearest the camera", "Man", "Woman", "Boy", "Girl", "Child", "No person", "Unclear"),
    "count": {"description": "How many people are visible", "required": True, "selector": {"number": {"min": 0, "max": 20, "mode": "box"}}},
    "role": _choice("What this person seems to be here for", "delivery driver", "mail carrier", "worker or contractor", "police or official", "visitor", "passer-by", "unclear"),
    "company": {"description": "The company on the uniform, vest or vehicle, or empty", "required": True, "selector": {"text": {}}},
}


class No(Exception):
    """This isn't passed on."""


def let(m: dict, slug: str) -> dict:
    """-> what goes on to Home Assistant of something the app asks: nothing but what is named here. Raises No."""
    kind = m.get("type")
    if kind in LISTS:
        return {"type": kind}
    if kind == "config/entity_registry/get_entries":
        return {"type": kind, "entity_ids": _all(m.get("entity_ids"), ANY)}
    if kind == "subscribe_entities":
        return {"type": kind, "entity_ids": _all(m.get("entity_ids"), HEARD)}
    if kind == "subscribe_events" and m.get("event_type") in CHANGES:
        return {"type": kind, "event_type": m["event_type"]}
    if kind == "unsubscribe_events" and isinstance(m.get("subscription"), int):
        return {"type": kind, "subscription": m["subscription"]}
    if kind == "buttons":
        return {"type": "subscribe_trigger", "trigger": [{"trigger": "event", "event_type": PRESSED, "event_data": {"action": b}} for b in _all(m.get("buttons"), BUTTON)]}
    if kind == "administrator":
        return {"type": "config/auth/list"}  # (_back only tells about the one)
    if kind == "tell":
        return {"type": "call_service", "domain": "notify", "service": _one(m.get("phone"), PHONE), "service_data": _message(m.get("message"), slug)}
    if kind == "who":
        picture = {"media_content_id": f"media-source://media_source/local/nvr_timeline/{_one(m.get('picture'), OURS)}", "media_content_type": "image/jpeg"}
        data = {"entity_id": _one(m.get("ai"), AI), "task_name": "Who is at the camera", "instructions": ASK, "structure": SHAPE, "attachments": [picture]}
        return {"type": "call_service", "domain": "ai_task", "service": "generate_data", "service_data": data, "return_response": True}
    raise No(str(kind)[:80])


def _one(value: object, pattern: re.Pattern) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise No(str(value)[:80])
    return value


def _all(values: object, pattern: re.Pattern) -> list[str]:
    if not isinstance(values, list) or not values:  # (none would be all of them to Home Assistant)
        raise No("a list without names")
    return [_one(v, pattern) for v in values]


def _message(m: object, slug: str) -> dict:
    """A message with one of our texts, whose links open our page."""
    page = re.compile(rf"/app/{re.escape(slug)}/(?!.*\.\.)[\w./-]+")

    def fine(what: str, value: object) -> bool:
        if what in FIXED:
            return value in FIXED[what]
        if what == "actions":
            return isinstance(value, list) and all(isinstance(a, dict) and button(**a) for a in value)
        pattern = {"tag": TAG, "clickAction": page, "url": page}.get(what)
        if what == "image" and isinstance(value, str):
            folder, _, name = value.rpartition("/")
            return folder == "/media/local/nvr_timeline" and bool(OURS.fullmatch(name))
        return pattern is not None and isinstance(value, str) and bool(pattern.fullmatch(value))

    def button(action: object = "", title: object = "", uri: object = "", **more) -> bool:
        ours = action == "URI" and fine("url", uri) or not uri and isinstance(action, str) and bool(BUTTON.fullmatch(action))
        return ours and isinstance(title, str) and not more

    if not isinstance(m, dict) or set(m) != {"title", "message", "data"} or not isinstance(m["data"], dict):
        raise No("a message of another kind")
    title, text = m["title"], m["message"]
    if not isinstance(title, str) or text not in TEXTS:
        raise No("a message with another text")
    if bad := [what for what, value in m["data"].items() if not fine(what, value)]:
        raise No(f"a message with this {str(bad[0])[:40]}")
    return {"title": title, "message": text, "data": m["data"]}


class Door:
    def __init__(self) -> None:
        self._slug = ""
        self._net: aiohttp.ClientSession | None = None
        self._unix: aiohttp.ClientSession | None = None
        self._way: aiohttp.ClientSession | None = None  # the one of them that gets through
        self._runner: web.AppRunner | None = None

    async def open(self) -> str:
        """-> where it listens."""
        longest = aiohttp.ClientTimeout(total=30)
        self._net = aiohttp.ClientSession(headers={"Authorization": f"Bearer {KEY}"}, timeout=longest)
        self._unix = aiohttp.ClientSession(connector=aiohttp.UnixConnector(SOCKET), timeout=longest) if SOCKET else None
        await self._find_way()
        app = web.Application()
        app.router.add_get("/websocket", self._websocket)
        app.router.add_get("/options", self._options)
        app.router.add_post("/options", self._keep)
        app.router.add_get("/still/{camera}", self._still)
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", 0).start()
        return "http://{}:{}".format(*self._runner.addresses[0][:2])

    async def close(self) -> None:
        if self._runner:
            await self._runner.cleanup()
        for session in (self._net, self._unix):
            if session:
                await session.close()

    async def _find_way(self) -> None:
        before, self._way = self._way, self._net
        if self._unix:
            with contextlib.suppress(OSError):
                _, writer = await asyncio.open_unix_connection(SOCKET)
                writer.close()
                self._way = self._unix
        if self._way is not before:
            _LOGGER.info("The way to Home Assistant: %s", "the network" if self._way is self._net else "the Supervisor's socket")

    # ── what is asked once ──
    async def _self(self) -> dict:
        async with self._way.get(f"{SUPERVISOR}/addons/self/info") as r:
            d = (await r.json())["data"]
        self._slug = str(d["slug"])
        return {"slug": self._slug, "options": d["options"]}

    async def _options(self, _request: web.Request) -> web.Response:
        try:
            return web.json_response(await self._self())
        except GONE as err:
            return web.Response(status=502, text=type(err).__name__)

    async def _keep(self, request: web.Request) -> web.Response:
        """The recorder's address and login; the rest has to be as it is. Nor may there be a new "!secret name": the Supervisor puts one of
        Home Assistant's secrets in its place."""
        try:
            new, now = (await request.json())["options"], (await self._self())["options"]
            changed = {k for k in new.keys() | now.keys() if new.get(k) != now.get(k)}
            if not changed <= LOGIN or any("!secret" in str(new.get(k)) for k in changed):
                raise No(f"options: {', '.join(sorted(changed))[:80]}")
            async with self._way.post(f"{SUPERVISOR}/addons/self/options", json={"options": new}) as r:
                return web.Response(status=r.status)  # (without its words: they may hold the password)
        except No as why:
            return self._refuse(why)
        except GONE as err:
            return web.Response(status=502, text=type(err).__name__)

    async def _still(self, request: web.Request) -> web.Response:
        try:
            async with self._way.get(f"{SUPERVISOR}/core/api/camera_proxy/{_one(request.match_info['camera'], CAMERA)}") as r:
                return web.Response(status=r.status, body=await r.read() if r.status == 200 else None)
        except No as why:
            return self._refuse(why)
        except GONE as err:
            return web.Response(status=502, text=type(err).__name__)

    @staticmethod
    def _refuse(why: No) -> web.Response:
        _LOGGER.warning("Refused: %s", why)
        return web.Response(status=403)

    # ── what goes on ──
    async def _websocket(self, request: web.Request) -> web.StreamResponse:
        """Home Assistant's, logged in already."""
        try:
            await self._find_way()
            slug = self._slug or (await self._self())["slug"]
            there = await self._way.ws_connect(f"{SUPERVISOR}/core/websocket", max_msg_size=0, heartbeat=30)
        except GONE as err:
            return web.Response(status=502, text=type(err).__name__)
        async with there:
            try:
                await there.receive_json(timeout=ANSWER_S)  # auth_required
                await there.send_json({"type": "auth", "access_token": KEY})
                if (await there.receive_json(timeout=ANSWER_S)).get("type") != "auth_ok":
                    return web.Response(status=502, text="the login was refused")
            except GONE as err:
                return web.Response(status=502, text=type(err).__name__)
            here = web.WebSocketResponse()
            await here.prepare(request)
            users: dict[int, str] = {}  # question -> the user it is about
            last = 0
            back = asyncio.create_task(self._back(there, here, users))
            try:
                async for m in here:
                    if m.type != aiohttp.WSMsgType.TEXT:
                        continue
                    asked = json.loads(m.data)
                    n = asked.get("id")
                    try:
                        if type(n) is not int or n <= last:  # one number twice, and _back would take the one's answer for the other's
                            raise No("a question without a number of its own")
                        last, on = n, let(asked, slug)
                    except No as why:
                        _LOGGER.warning("Refused: %s", why)
                        await here.send_json({"id": n, "type": "result", "success": False, "error": {"code": "refused", "message": "this app doesn't let itself do that"}})
                        continue
                    if asked["type"] == "administrator":
                        users[n] = str(asked.get("user"))
                    await there.send_json({"id": n, **on})
            except (ConnectionError, aiohttp.ClientError):
                pass  # it went away in the middle of a word
            finally:
                back.cancel()
                await asyncio.gather(back, return_exceptions=True)
        return here

    @staticmethod
    async def _back(there: aiohttp.ClientWebSocketResponse, here: web.WebSocketResponse, users: dict[int, str]) -> None:
        async for m in there:
            if m.type != aiohttp.WSMsgType.TEXT:
                continue
            text = m.data
            if users and (d := json.loads(text)).get("type") == "result" and d.get("id") in users:
                user = users.pop(d["id"])
                text = json.dumps({**d, "result": any(u["id"] == user and (u["is_owner"] or u["is_active"] and "system-admin" in u["group_ids"]) for u in d.get("result") or ())})
            await here.send_str(text)
        await here.close()


async def run() -> int:
    """The way there, and then the app, as long as it runs. -> what it ended with"""
    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    ctypes.CDLL(None).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0)  # nobody else in here can read this program's memory now, or what it was started with
    door, env = Door(), dict(os.environ)
    if KEY or SOCKET:
        env = {k: v for k, v in env.items() if not KEY or KEY not in v} | {"NT_DOOR": await door.open()}
    app = await asyncio.create_subprocess_exec(sys.executable, "-u", APP, env=env)

    def stop() -> None:
        with contextlib.suppress(ProcessLookupError):
            app.terminate()

    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop)
    ended = await app.wait()
    await door.close()
    return ended if ended >= 0 else 128 - ended


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
