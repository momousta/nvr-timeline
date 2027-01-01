"""The add-on's web server. Only Home Assistant's ingress may talk to it, so whoever sees this page has logged in there.

    GET  /                          the page (static/)
    GET  /timeline/cameras.json     the cameras, or what is missing before there are any
    GET  /timeline/v/<camera>/<event>.mp4  the video of what happened at a camera without a recorder; ?save: as a file with a name
    GET  /timeline/live.json        what the page asks every few seconds: today's pictures, and which other days have changed
    GET  /timeline/i/<day>.json     which pictures of a day there are (days since 1970, UTC)
    GET  /timeline/f/<camera>/<level>/<day>/<sheet>.jpg   twelve or more of them (sheets.py)
    GET  /timeline/e/<day>.json     what the cameras saw that day (events.py)
    GET  /timeline/t/<camera>/<kind>_<start>.jpg   a small picture of it
    GET  /timeline/c/<camera>/<kind>_<start>.gif   the photo (.jpg) or GIF that an automation of the user's saved of it (files.py)
    GET  /api/live?src=<stream>     websocket: a camera's live video, from go2rtc
    GET  /api/talk?channel=N        websocket: the viewer's microphone (16 kHz mono 16-bit PCM) to a camera's speaker
    POST /api/play                  {channel, stream: sub|main, time: ms, client}  the recording that holds a moment, on its way
    GET  /api/status/<name>         ?c=<client>&t=<seconds into it>  how far it is
    POST /api/stop/<name>           ?c=<client>  this viewer is done
    GET  /hls/<name>/...            index.m3u8, init.mp4 and the segments (hls.py)
    POST /api/cut                   {channel, stream, from, to: ms, title}  a part of the recordings as a file -> {id, state, progress}
    GET  /api/cut/<id>              {state: waiting|reading|done|error|cancelled, progress 0-1, message?, url?, file?, bytes?}
    POST /api/cut/<id>/cancel
    GET  /api/state                 lights, sirens and what the cameras see
    POST /api/light                 {cameras: [id], on}
    POST /api/show                  {hidden: [type]}  what nobody here wants to see: person, car, animal, visitor. Or {indoor: [id]}, the cameras that
                                    are indoors, or {where: outdoor|indoor|both}, whose events the page of all cameras shows
    POST /api/others                {cameras: [entity]}  which of Home Assistant's own cameras show here too
    POST /api/motion                {camera: entity, on}  does a movement there make a video?
    POST /api/watch                 {camera: entity, on}  somebody watches it (told every few seconds), or has stopped -> {filmed}
    POST /api/phones                {phones: [id]}  which phones are called when somebody rings, and told what the cameras see
    POST /api/alerts                {alerts: {camera: [type]}}  what they are told: person, car, animal, motion
    POST /api/snooze                {cameras: [id], until: <ms>}  nothing about these until then; 0: again at once
    POST /api/names                 {ai: entity}  which AI of Home Assistant's names who is seen ("": none); for its administrators
    POST /api/ring                  {camera: entity}  a try: calls them
    GET  /api/ring/<camera>/<name>  {fresh, test}: did somebody just ring there, and was it only a try? (Answer's link asks before it opens the microphone)
    POST /api/setup                 {address, username, password}  the recorder, at the first start; for administrators of Home Assistant
    POST /api/siren                 {camera: id | "all", seconds}; 0 stops it
    POST /api/save                  ?channel=&time=<ms>&title=  a picture from the screen -> {url, file}: named and dated
    GET  /export/<id>/<file>        a picture or a part, as an attachment (kept 30 minutes)
    GET  /api/health

For the user's own automations and add-ons, with the token from the options ("Authorization: Bearer ..."), and for nobody else:

    GET  /api/clip                  ?camera=<id>&start=-3&duration=5&format=gif|mp4|jpg&fps=4&width=400   the last seconds, from memory (recent.py)
    POST /api/frames                {channel (from 0), stream, from, to: ms}  the keyframes of a stretch, up to now
                                    -> {codec, complete, frames: [{t: ms, key: true, data: <base64, Annex B>}]}
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Awaitable, Callable
from urllib.parse import quote

import aiohttp
from aiohttp import WSCloseCode, WSMsgType, web

import hls
import recent
from alerts import NAMES, Alerts
from baichuan import BcError
from controls import MAX_SIREN_S, Controls
from cut import MAX_CUT_S, Cutter
from discover import Camera
from door import AI
from events import Events
from exports import MAX_SNAPSHOT_BYTES, Exports, clean_title, file_name, image_type, jpeg_with_time, local_time
from first import FirstStart
from fmp4mux import MuxError
from others import Others
from past import KeyReader
from play import Players
from reolink import STREAMS, NvrClient, NvrError
from replay import ReplayJob, Superseded
from streams import Streams
from talk import RATE as TALK_RATE
from talk import TalkError, TalkManager
from tapes import Tapes
from timeline import Timeline
from views import Views

_LOGGER = logging.getLogger("nvr_timeline.server")
ALLOWED = frozenset(filter(None, os.environ.get("NT_ALLOWED", "172.30.32.2,127.0.0.1,::1").split(",")))  # the ingress gateway, and this container
SHEET = re.compile(r"([a-z0-9_]{1,40}|camera\.[a-z0-9_]{1,200})/(2|1|h|o)/(\d{5})/(\d{1,9})\.jpg")
FOR_SCRIPTS = ("/api/clip", "/api/frames")
SHORTEST_TOKEN = 32
CLIPS = {"gif": "image/gif", "mp4": "video/mp4", "jpg": "image/jpeg"}
LONGEST_FRAMES_MS, FRAMES_WAITING, WHOLE_MS = 180_000, 4, 2_500
NO_STORE = {"Cache-Control": "no-store"}
FOREVER = {"Cache-Control": "private, max-age=31536000, immutable"}
STATIC = ("view.js", "hls.light.min.js")
LOOKING = "Looking for the cameras…"
CLIENT = re.compile(r"[A-Za-z0-9_-]{1,64}")
OTHER = re.compile(r"camera\.[a-z0-9_]{1,200}")
WHERE = {"outdoor", "indoor", "both"}
MOST_OTHERS = 24
LONGEST_SNOOZE_S = 7 * 86400
TALK_IDLE_S, TALK_MAX_S = 20.0, 600.0
INIT_S = 20.0
PART_BYTES_S = {"sub": 170_000, "main": 2_000_000}  # a second of a part, at most
LEAST_FREE = 1_000_000_000  # what a part must leave on Home Assistant's disk
TOGETHER_S = 0.1  # video that comes within this time goes on in one message


def error(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": code, "message": message}, status=status, headers=NO_STORE)


def user_of(request: web.Request) -> str:
    """Who is looking: the ingress says so, and takes out what a browser says about it."""
    return request.headers.get("X-Remote-User-Id", "")


MOST_TROUBLES = 30  # an hour, in the log


class Server:
    def __init__(self, version: str, static: str, nvr: NvrClient, streams: Streams, controls: Controls, talk: TalkManager, exports: Exports, timeline: Timeline, events: Events, players: Players, cutter: Cutter, others: Others, alerts: Alerts, first: FirstStart, options: dict | None = None, views: Views | None = None, frames: KeyReader | None = None, tapes: Tapes | None = None) -> None:
        """`options`: the user's; `frames`: reads for /api/frames only; `tapes`: what this app records itself."""
        self.version, self.static = version, static
        self.views, self.frames, self.tapes = views, frames, tapes
        self.siren_script = str((options or {}).get("siren_script") or "")
        self.token = str((options or {}).get("api_token") or "")
        if self.token and len(self.token) < SHORTEST_TOKEN:
            _LOGGER.warning("api_token is shorter than %d characters: nothing is let in with it", SHORTEST_TOKEN)
            self.token = ""
        self._clips = ThreadPoolExecutor(8, "clip")  # (each waits until its last second has happened)
        self._asked = 0  # how many wait for keyframes
        self._idle: asyncio.Task | None = None
        self.nvr, self.streams, self.controls, self.talk, self.exports = nvr, streams, controls, talk, exports
        self.timeline, self.events, self.players, self.cutter, self.others, self.alerts, self.first = timeline, events, players, cutter, others, alerts, first
        self.cameras: list[Camera] = []
        self.recorder: dict = {}
        self.problem = LOOKING
        self.asks = False  # the page may ask for the recorder's address and login
        self.started = time.time()
        self._session: aiohttp.ClientSession | None = None
        self._open: set[web.WebSocketResponse] = set()
        self._view = ""
        self._troubles: list[float] = []  # when a page has told of one

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self._guard], client_max_size=MAX_SNAPSHOT_BYTES)
        for method, path, handler in (
            ("GET", "/", self.index), ("GET", "/static/{file}", self.file), ("GET", "/timeline/cameras.json", self.cameras_json),
            ("GET", "/timeline/live.json", self.live_json), ("GET", "/timeline/i/{day}.json", self.day_json),
            ("GET", "/timeline/f/{sheet:.+}", self.sheet), ("GET", "/timeline/e/{day}.json", self.events_json), ("GET", "/timeline/t/{camera}/{name}.jpg", self.event_picture),
            ("GET", "/timeline/v/{camera}/{name}.mp4", self.video), ("GET", "/timeline/c/{camera}/{name}.{ending:gif|jpg}", self.clip_of),
            ("GET", "/api/clip", self.clip), ("POST", "/api/frames", self.key_frames),
            ("GET", "/api/live", self.live), ("GET", "/api/talk", self.talking),
            ("POST", "/api/play", self.play), ("GET", "/api/status/{name}", self.status), ("POST", "/api/stop/{name}", self.stop), ("POST", "/api/trouble", self.trouble),
            ("GET", "/hls/{name}/index.m3u8", self.playlist), ("GET", "/hls/{name}/init.mp4", self.init), ("GET", "/hls/{name}/{segment}", self.segment),
            ("POST", "/api/cut", self.cut), ("GET", "/api/cut/{id}", self.cut_status), ("POST", "/api/cut/{id}/cancel", self.cut_cancel),
            ("GET", "/api/state", self.state), ("POST", "/api/light", self.light), ("POST", "/api/siren", self.siren), ("POST", "/api/show", self.show), ("POST", "/api/others", self.set_others),
            ("POST", "/api/motion", self.set_motion), ("POST", "/api/watch", self.watch), ("POST", "/api/phones", self.set_phones), ("POST", "/api/alerts", self.set_alerts), ("POST", "/api/snooze", self.snooze), ("POST", "/api/names", self.set_names), ("POST", "/api/ring", self.try_ring), ("GET", "/api/ring/{camera}/{name}", self.ring),
            ("POST", "/api/setup", self.set_up),
            ("POST", "/api/save", self.save), ("GET", "/export/{id}/{file}", self.export), ("GET", "/api/health", self.health),
        ):  # fmt: skip
            app.router.add_route(method, path, handler)
        app.cleanup_ctx.append(self._client)
        app.on_shutdown.append(self._hang_up)
        return app

    async def _hang_up(self, _app: web.Application) -> None:
        """The app stops. A page would hold on to its live video, and Home Assistant doesn't wait for long."""
        if self._open:
            await asyncio.wait([asyncio.create_task(ws.close(code=WSCloseCode.GOING_AWAY)) for ws in self._open], timeout=2)

    async def _client(self, _app: web.Application):
        self._session = aiohttp.ClientSession()
        yield
        await self._session.close()

    @web.middleware
    async def _guard(self, request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]) -> web.StreamResponse:
        if request.path in FOR_SCRIPTS:
            if not self.token or not hmac.compare_digest(request.headers.get("Authorization", "").encode("utf-8", "surrogateescape"), f"Bearer {self.token}".encode()):
                return error(401, "token", "The token is missing or wrong")
        elif request.remote not in ALLOWED:
            _LOGGER.warning("Refused a request from %s: only Home Assistant's ingress is let in", request.remote)
            return web.Response(status=403, text="Only through Home Assistant")
        try:
            return await handler(request)
        except Superseded:  # the player went elsewhere and dropped this request (hls.js asks again after a 504)
            return error(504, "superseded", "A newer request moved the replay")
        except (NvrError, BcError) as err:
            return error(502, "nvr", str(err))
        except MuxError as err:
            return error(500, "media", str(err))
        except (KeyError, TypeError, ValueError):
            return error(400, "bad_request", "That request makes no sense here")

    def _rev(self) -> str:
        return hashlib.sha256(json.dumps([self.asks, self._can(), sorted(self.events.hidden), self._places(), self.others.public(), self.alerts.public(), *self._cameras()]).encode()).hexdigest()[:10]

    def _places(self) -> dict:
        return {k: self.others.settings[k] for k in ("indoor", "where")}

    def _can(self) -> dict:
        return {"track": self.timeline.on, "play": True, "events": self.events.works or bool(self.events.also or self.events.files)}

    def _cameras(self) -> list[dict]:
        out = []
        for c in self.cameras:
            there = self.others.there(c) if c.channel is not None else {}
            # (Home Assistant's siren only for the user's script: the recorder's own way knows seconds.)
            out.append({**c.public({k: e for k, e in there.items() if k != "siren" or self.siren_script}), "cells": self.timeline.cells(c.cell)})
        return out

    # ── the page ──
    async def index(self, _request: web.Request) -> web.Response:
        with open(os.path.join(self.static, "index.html"), encoding="utf-8") as f:
            return web.Response(text=f.read().replace("{version}", self._view_version()), content_type="text/html", headers=NO_STORE)

    def _view_version(self) -> str:
        if not self._view:
            with open(os.path.join(self.static, "view.js"), "rb") as f:
                self._view = hashlib.sha256(f.read()).hexdigest()[:10]
        return self._view

    async def file(self, request: web.Request) -> web.StreamResponse:
        name = request.match_info["file"]
        if name == "version":  # of view.js, for the cards on a dashboard
            return web.Response(text=self._view_version(), headers=NO_STORE)
        if name not in STATIC:
            return error(404, "not_found", "Not found")
        return web.FileResponse(os.path.join(self.static, name), headers={**(FOREVER if request.query_string else NO_STORE), "Content-Type": "text/javascript"})

    async def cameras_json(self, request: web.Request) -> web.Response:
        return web.json_response({
            "setup": await self.first.public(user_of(request)) if self.asks and all(c.channel is None for c in self.cameras) else None,
            "rev": self._rev(), "problem": self.problem, "recorder": self.recorder, "levels": self.timeline.levels(), "fine": list(self.timeline.levels()),
            "can": self._can(), "hidden": sorted(self.events.hidden), **self._places(), **self.others.public(), **self.alerts.public(),
            "siren_script": self.siren_script, "clips": self.events.files is not None, "cameras": self._cameras(),
        }, headers=NO_STORE)  # fmt: skip

    async def live_json(self, _request: web.Request) -> web.Response:
        now = time.time()
        self.events.watch()
        return web.json_response({"now": round(now, 1), **self.timeline.live(now), "e": self.events.versions(), "rec": self.views.recording() if self.views else {}, "tapes": self.tapes.since() if self.tapes else {}, "asking": self.events.asking(now), "cameras": self._rev(), "problem": self.problem}, headers=NO_STORE)

    async def day_json(self, request: web.Request) -> web.Response:
        return web.json_response(self.timeline.day(int(request.match_info["day"])), headers=NO_STORE)

    async def sheet(self, request: web.Request) -> web.StreamResponse:
        m = SHEET.fullmatch(request.match_info["sheet"])
        path = self.timeline.root / "f" / m[1] / m[2] / m[3] / f"{m[4]}.jpg" if m else None
        if path is None or not self.timeline.shows(m[1]) or not path.exists():
            return error(404, "not_found", "No such picture")
        return web.FileResponse(path, headers=FOREVER)  # (its address says how many pictures are in it)

    async def events_json(self, request: web.Request) -> web.Response:
        return web.json_response(self.events.day(int(request.match_info["day"])), headers=NO_STORE)

    async def video(self, request: web.Request) -> web.StreamResponse:
        camera, name = request.match_info["camera"], request.match_info["name"]
        path = self.others.keeper.video(camera, name)
        if (path is None or not path.exists()) and self.events.files:
            path = self.events.files.path(camera, name, "mp4")
        if path is None or not path.exists():
            return error(404, "gone", "There is no video of this any more")
        headers = dict(FOREVER)
        if "save" in request.query:
            whose = self.others.by_id(camera) or next((c for c in self.cameras if c.id == camera), None)
            title, at = clean_title(whose.name if whose else "") or "Camera", int(name.rsplit("_", 1)[1])
            headers["Content-Disposition"] = f'attachment; filename="{file_name(title, local_time(at * 1000, self.nvr.cached_offset()), "mp4")}"'
        return web.FileResponse(path, headers=headers)

    async def clip_of(self, request: web.Request) -> web.StreamResponse:
        path = self.events.files.path(request.match_info["camera"], request.match_info["name"], request.match_info["ending"]) if self.events.files else None
        if path is None or not path.exists():
            return error(404, "gone", "There is no picture of this any more")
        return web.FileResponse(path, headers=FOREVER)

    async def event_picture(self, request: web.Request) -> web.StreamResponse:
        cam = request.match_info["camera"]
        path = self.events.picture(cam, request.match_info["name"]) if self.timeline.shows(cam) else None
        if path is None or not path.exists():
            return error(404, "not_yet", "It is being made")  # (at once: a browser has few connections, and the page asks again)
        return web.FileResponse(path, headers=FOREVER)

    async def health(self, _request: web.Request) -> web.Response:
        return web.json_response({
            "version": self.version, "up_s": round(time.time() - self.started), "recorder": self.recorder, "problem": self.problem,
            "cameras": {c.id: c.online for c in self.cameras}, "streams": self.streams.running, "timeline": self.timeline.health(), "events": self.events.health(),
            "recorded_s": self.tapes.health() if self.tapes else {},
            "playing": {j.name: {"state": j.state, "viewers": len(j.clients), "seeks": j.seeks} for j in self.players.jobs.values()}, "saving": self.cutter.busy, "last_error": self.nvr.last_error,
        }, headers=NO_STORE)  # fmt: skip

    # ── for the user's own automations and add-ons ──
    async def clip(self, request: web.Request) -> web.Response:
        q = request.query
        tap = self.timeline.taps.get(q.get("camera", ""))
        if tap is None:
            return error(404, "no_stream", "No such camera, or none of the recorder's")
        kind, start, duration = q.get("format", "gif"), float(q.get("start", -3)), float(q.get("duration", 5))
        make = {
            "gif": lambda: recent.gif(tap, start, duration, float(q.get("fps", 4)), int(q.get("width", 400))), "mp4": lambda: recent.mp4(tap, start, duration),
            "jpg": lambda: recent.jpeg(tap, start, int(q.get("width", 4096))),
        }[kind]  # fmt: skip
        try:
            data = await asyncio.get_running_loop().run_in_executor(self._clips, make)
        except recent.ClipError as err:
            return error(503, "no_video", str(err))
        return web.Response(body=data, content_type=CLIPS[kind], headers=NO_STORE)

    async def key_frames(self, request: web.Request) -> web.Response:
        d = await request.json()
        from_ms, to_ms = int(d["from"]), int(d["to"])
        channel, stream = self._moment(d["channel"], d.get("stream", "sub"), from_ms, to_ms)
        if isinstance(channel, str) or not 0 < to_ms - from_ms <= LONGEST_FRAMES_MS:
            raise ValueError
        if self._asked >= FRAMES_WAITING:
            return error(429, "busy", "Too many ask for frames")
        self._asked += 1
        try:
            got = await self.frames.read(channel, from_ms, to_ms, 0, stream, edge=True)
        finally:
            self._asked -= 1
            if self._idle is None or self._idle.done():
                self._idle = asyncio.create_task(self._close_frames())
        frames = [{"t": t, "key": True, "data": base64.b64encode(data).decode()} for t, data in got.frames]
        return web.json_response({"codec": got.codec, "complete": bool(frames) and frames[-1]["t"] >= to_ms - WHOLE_MS, "error": "", "frames": frames}, headers=NO_STORE)

    async def _close_frames(self) -> None:
        while self.frames.connected:
            await asyncio.sleep(30)
            await self.frames.close(idle=True)

    # ── live ──
    async def live(self, request: web.Request) -> web.StreamResponse:
        """The page's websocket, joined to go2rtc's."""
        src = request.query.get("src", "")
        if src not in self.streams.names:
            return error(404, "no_stream", "No such camera")
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=0, compress=False)
        await ws.prepare(request)
        self._open.add(ws)
        try:
            address, headers = self.streams.ws(src)
            async with self._session.ws_connect(address, headers=headers, max_msg_size=0) as up:
                await self._join(ws, up)
        except (aiohttp.ClientError, OSError) as err:
            _LOGGER.info("%s: no live video (%s)", src, type(err).__name__)
        finally:
            self._open.discard(ws)
            await ws.close()
        return ws

    @staticmethod
    async def _join(page: web.WebSocketResponse, up: aiohttp.ClientWebSocketResponse) -> None:
        """go2rtc sends every frame by itself, a whole piece of MP4 each. Joined, they are still that, and Home Assistant, which
        hands each message on twice, has a fraction of the work."""
        waiting: list[bytes] = []
        some = asyncio.Event()

        async def ask() -> None:
            async for m in page:
                if m.type == WSMsgType.TEXT:
                    await up.send_str(m.data)

        async def hear() -> None:
            async for m in up:
                if m.type == WSMsgType.BINARY:
                    waiting.append(m.data)
                    some.set()
                elif m.type == WSMsgType.TEXT:
                    await page.send_str(m.data)

        async def tell() -> None:
            while True:
                await some.wait()
                some.clear()
                data = b"".join(waiting)
                waiting.clear()
                await page.send_bytes(data)
                await asyncio.sleep(TOGETHER_S)

        tasks = [asyncio.create_task(t()) for t in (ask, hear, tell)]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)  # one side hung up: so does the other
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def talking(self, request: web.Request) -> web.StreamResponse:
        channel = int(request.query["channel"])
        camera = next((c for c in self.cameras if c.channel == channel and c.talk), None)
        if camera is None:
            return error(404, "talk", "This camera has no speaker")
        ws = web.WebSocketResponse(heartbeat=15.0, max_msg_size=1 << 16)
        await ws.prepare(request)
        self._open.add(ws)
        try:
            async with self.talk.session(channel) as session:
                await ws.send_json({"state": "talking", "rate": TALK_RATE})
                started = time.monotonic()
                while time.monotonic() - started < TALK_MAX_S:
                    try:
                        msg = await ws.receive(timeout=TALK_IDLE_S)
                    except asyncio.TimeoutError:
                        break
                    if msg.type == WSMsgType.BINARY:
                        await session.write(msg.data)
                    elif msg.type != WSMsgType.TEXT or msg.data == "stop":
                        break
        except (TalkError, BcError) as err:
            _LOGGER.info("Talk to %s: %s", camera.name, err)
            if not ws.closed:
                await ws.send_json({"state": "error", "message": str(err)})
        finally:
            self._open.discard(ws)
            await ws.close()
        return ws

    # ── recordings ──
    def _moment(self, channel: object, stream: object, *times: int) -> tuple[int | str, str]:
        """`channel`: as the page knows it (Camera.records)."""
        if not any(c.records == channel for c in self.cameras):
            channel = int(channel)
        if stream not in STREAMS or not any(c.records == channel for c in self.cameras) or not all(0 < t <= time.time() * 1000 + 86_400_000 for t in times):
            raise ValueError
        return channel, stream

    @staticmethod
    def _client_of(request: web.Request) -> str | None:
        c = request.query.get("c", "")
        return c if CLIENT.fullmatch(c) else None

    async def play(self, request: web.Request) -> web.Response:
        d = await request.json()
        t_ms, client = int(d["time"]), str(d.get("client") or "")
        channel, stream = self._moment(d["channel"], d.get("stream", "sub"), t_ms)
        rec = await (asyncio.to_thread(self.tapes.find, channel, t_ms) if isinstance(channel, str) else self.nvr.find(channel, stream, t_ms))
        if rec is None:
            return error(404, "no_recording", "There is no recording of this moment")
        at = min(max(0.0, (t_ms - rec.start_ms) / 1000), max(0.0, rec.duration_s - 1))
        job = await self.players.start(rec, int(at * 1000), client if CLIENT.fullmatch(client) else None)
        return web.json_response(job.status(at), headers=NO_STORE)

    async def status(self, request: web.Request) -> web.Response:
        job = self.players.get(request.match_info["name"])
        if job is None or self.players.has_left(self._client_of(request)):
            return error(404, "gone", "This recording is no longer being played")
        job.touch(self._client_of(request))
        t = request.query.get("t")
        return web.json_response(job.status(float(t) if t else None), headers=NO_STORE)

    async def stop(self, request: web.Request) -> web.Response:
        job, client = self.players.get(request.match_info["name"]), self._client_of(request)
        self.players.leave(client)
        if job is not None:
            self.players.release(job, client)
        return web.json_response({}, headers=NO_STORE)

    async def trouble(self, request: web.Request) -> web.Response:
        """A page says why a recording doesn't play on its device, or once that it does (`fine`). Only for the log."""
        said = await request.json()
        text = "".join(c if c.isprintable() else " " for c in str(said.get("text", "")))[:700]
        now = time.monotonic()
        self._troubles = [t for t in self._troubles if now - t < 3600]
        if text and len(self._troubles) < MOST_TROUBLES:
            self._troubles.append(now)
            old = " (its page is from before an update)" if said.get("view") not in (None, "", self._view_version()) else ""
            _LOGGER.log(logging.INFO if said.get("fine") else logging.WARNING, "A recording on somebody's device%s: %s", old, text)
        return web.json_response({}, headers=NO_STORE)

    async def _job(self, request: web.Request) -> ReplayJob:
        if self.players.has_left(self._client_of(request)):
            raise web.HTTPGone
        job = await self.players.again(request.match_info["name"])
        if job is None:
            raise NvrError("it has no such recording")
        job.touch(self._client_of(request))
        return job

    async def playlist(self, request: web.Request) -> web.Response:
        job, start, client = await self._job(request), request.query.get("start"), self._client_of(request)
        start = float(start) if start else None
        if start is not None and job.muxer is None:
            job.demand_ms = int(start * 1000)  # one that was started again begins where the player will
        body = hls.playlist(job.plan(), f"?c={client}" if client else "", start)
        return web.Response(text=body, content_type="application/vnd.apple.mpegurl", headers=NO_STORE)

    async def init(self, request: web.Request) -> web.Response:
        return web.Response(body=await (await self._job(request)).init_segment(INIT_S), content_type="video/mp4", headers=NO_STORE)

    async def segment(self, request: web.Request) -> web.Response:
        part = hls.parse(request.match_info["segment"])
        if part is None:
            return error(404, "not_found", "No such segment")
        job = await self._job(request)
        try:
            gops = await job.ensure(*part)
        except BcError as err:
            if isinstance(err, Superseded) or job.active:
                raise
            return error(404, "gone", "This recording is no longer being played")
        if not gops:
            return error(504, "not_ready", "That part hasn't come yet")
        job.touch(self._client_of(request))
        data = job.segment(gops, part[0] // int(job.grid_s * 1000) + 1)
        return web.Response(body=data, content_type="video/mp4", headers=NO_STORE)

    async def cut(self, request: web.Request) -> web.Response:
        d = await request.json()
        from_ms, to_ms = int(d["from"]), min(int(d["to"]), int(time.time() * 1000))
        channel, stream = self._moment(d["channel"], d.get("stream", "sub"), from_ms, to_ms)
        if from_ms >= to_ms:
            raise ValueError
        seconds, most = (to_ms - from_ms) / 1000, MAX_CUT_S[stream]
        if seconds > most + 1:
            return error(413, "too_long", f"At most {most // 60} minutes at a time in {'Low' if stream == 'sub' else 'High'}")
        os.makedirs(self.exports.folder, exist_ok=True)
        size = seconds * PART_BYTES_S[stream]
        if isinstance(channel, str):
            size = sum(p.size for _, p in await asyncio.to_thread(self.tapes.parts, channel, from_ms, to_ms))
        if shutil.disk_usage(self.exports.folder).free < LEAST_FREE + 2 * size:  # (it is there twice for a moment)
            return error(507, "disk", "Home Assistant's disk is too full for a part this long")
        name = next(c.name for c in self.cameras if c.records == channel)
        cut = self.cutter.start(channel, stream, from_ms, to_ms, clean_title(d.get("title")) or clean_title(name) or "Camera")
        return web.json_response(cut.status(), headers=NO_STORE)

    async def cut_status(self, request: web.Request) -> web.Response:
        cut = self.cutter.cuts.get(request.match_info["id"])
        if cut is None:
            return error(404, "gone", "This part is no longer kept")
        body = cut.status()
        if (item := cut.item) is not None:
            body.update(url=f"export/{item.id}/{quote(item.filename)}", file=item.filename, bytes=item.size, seconds=round(cut.seconds, 1))
        return web.json_response(body, headers=NO_STORE)

    async def cut_cancel(self, request: web.Request) -> web.Response:
        self.cutter.cancel(request.match_info["id"])
        return web.json_response({}, headers=NO_STORE)

    # ── the first start ──
    async def set_up(self, request: web.Request) -> web.Response:
        if not await self.first.may(user_of(request)):
            return error(403, "not_you", "Only an administrator of Home Assistant can do this.")
        d = await request.json()
        try:
            await self.first.connect(str(d["address"]), str(d["username"]), str(d["password"]))
        except NvrError as err:
            return error(422, "not_yet", str(err))
        self.problem, self.asks = LOOKING, False
        return web.json_response({}, headers=NO_STORE)

    # ── light, siren ──
    async def state(self, _request: web.Request) -> web.Response:
        return web.json_response(await self.controls.state(), headers=NO_STORE)

    async def show(self, request: web.Request) -> web.Response:
        d = await request.json()
        if new := {k: d[k] for k in ("indoor", "where") if k in d}:
            known = {c.id for c in self.cameras} | {*self.others.settings["others"], *self.others.settings["indoor"]}
            if not set(new.get("indoor", ())) <= known or new.get("where", "both") not in WHERE:
                raise ValueError
            if "indoor" in new:
                new["indoor"] = sorted(set(new["indoor"]))
            await self.others.settings.put(**new)
        if "hidden" in d or not new:
            await self.events.hide([str(t) for t in d["hidden"]])
        return await self.state(request)

    # ── cameras of Home Assistant's own ──
    async def set_others(self, request: web.Request) -> web.Response:
        ids = list(dict.fromkeys(str(i) for i in (await request.json())["cameras"]))
        if len(ids) > MOST_OTHERS or not all(OTHER.fullmatch(i) for i in ids):
            raise ValueError
        await self.others.choose(ids)
        return await self.state(request)

    async def set_motion(self, request: web.Request) -> web.Response:
        d = await request.json()
        if not self.others.by_id(str(d["camera"])):
            raise ValueError
        await self.others.settings.put(motion={**self.others.settings["motion"], str(d["camera"]): bool(d["on"])})
        return await self.state(request)

    async def watch(self, request: web.Request) -> web.Response:
        d = await request.json()
        return web.json_response({"filmed": self.others.keeper.watch(str(d["camera"]), bool(d["on"]))}, headers=NO_STORE)

    async def set_phones(self, request: web.Request) -> web.Response:
        there = [p["id"] for p in self.others.home.phones]
        wanted = {str(p) for p in (await request.json())["phones"]}
        if not wanted <= set(there):
            raise ValueError
        await self.others.settings.put(phones=sorted(wanted))
        await self.alerts.listen()
        return await self.state(request)

    def _cams(self, ids) -> list[str]:
        """Names of cameras, also of one that has an alert and is gone meanwhile."""
        ids = [str(i) for i in ids]
        if not set(ids) <= {c.id for c in self.cameras} | {o.id for o in self.others.found} | set(self.alerts.settings["alerts"]):
            raise ValueError
        return ids

    async def set_alerts(self, request: web.Request) -> web.Response:
        wanted = dict((await request.json())["alerts"])
        if not {t for types in wanted.values() for t in types} <= set(NAMES):
            raise ValueError
        await self.alerts.choose({cam: sorted(set(wanted[cam])) for cam in self._cams(wanted) if wanted[cam]})
        return await self.state(request)

    async def snooze(self, request: web.Request) -> web.Response:
        d = await request.json()
        await self.alerts.snooze(self._cams(d["cameras"]), min(float(d["until"]) / 1000, time.time() + LONGEST_SNOOZE_S))
        return await self.state(request)

    async def set_names(self, request: web.Request) -> web.Response:
        """An AI gets photos from then on: an administrator says so, or nobody."""
        if not await self.first.may(user_of(request)):
            return error(403, "not_you", "Only an administrator of Home Assistant can do this.")
        ai = str((await request.json())["ai"])
        if ai and not AI.fullmatch(ai):
            raise ValueError
        await self.alerts.shots.names.choose(ai)
        return await self.state(request)

    async def try_ring(self, request: web.Request) -> web.Response:
        other = self.others.by_id(str((await request.json())["camera"]))
        if other is None or not other.bells:
            return error(404, "no_bell", "Nobody can ring at this camera")
        self.others.bell.ring(other, test=True)
        return await self.state(request)

    async def ring(self, request: web.Request) -> web.Response:
        return web.json_response(self.others.bell.told(request.match_info["camera"], request.match_info["name"]), headers=NO_STORE)

    async def light(self, request: web.Request) -> web.Response:
        d = await request.json()
        await self.controls.light([c for c in self.cameras if c.id in d["cameras"]], bool(d["on"]))
        return await self.state(request)

    async def siren(self, request: web.Request) -> web.Response:
        d = await request.json()
        seconds = float(d["seconds"])
        if not 0 <= seconds <= MAX_SIREN_S:
            raise ValueError
        await self.controls.siren([c for c in self.cameras if d["camera"] in ("all", c.id)], seconds)
        return await self.state(request)

    # ── saved to the viewer's device ──
    async def save(self, request: web.Request) -> web.Response:
        channel, t_ms = int(request.query["channel"]), int(request.query["time"])
        if not 0 <= channel <= 63 or not 0 < t_ms <= time.time() * 1000 + 86_400_000:
            raise ValueError
        data = await request.read()
        kind = image_type(data)
        if kind is None:
            return error(415, "not_an_image", "Send a JPEG or PNG")
        when = local_time(t_ms, self.nvr.cached_offset())
        name = file_name(clean_title(request.query.get("title")) or f"Camera {channel + 1}", when, kind)
        if kind == "jpg":
            data = jpeg_with_time(data, when)
        item = await asyncio.to_thread(self.exports.add, data, name, "image/jpeg" if kind == "jpg" else "image/png")
        return web.json_response({"url": f"export/{item.id}/{quote(name)}", "file": name, "bytes": item.size}, headers=NO_STORE)

    async def export(self, request: web.Request) -> web.StreamResponse:
        item = self.exports.get(request.match_info["id"])
        if item is None or not os.path.exists(item.path):
            return error(404, "gone", "This file is no longer kept (30 minutes)")
        disposition = 'attachment; filename="' + item.filename.replace('"', "") + '"'
        return web.FileResponse(item.path, headers={"Content-Type": item.content_type, "Content-Disposition": disposition, **NO_STORE})
