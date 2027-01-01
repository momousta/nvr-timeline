"""Live video: go2rtc, as a child of this add-on (v1.11.0, MIT, github.com/AlexxIT/go2rtc).

It holds at most one connection to the recorder per stream, shared by everybody who watches it, and none for a stream that
nobody watches. It only listens inside this container; the page reaches it through server.py.

Whoever runs a go2rtc of their own can name its streams in the options. Those cameras then come from there, over WebRTC too, and the
child has nothing to do with them.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import urllib.request
from typing import Callable
from urllib.parse import quote

from discover import Camera
from reolink import Credentials

_LOGGER = logging.getLogger("nvr_timeline.streams")
BINARY = os.environ.get("NT_GO2RTC", "/usr/local/bin/go2rtc")
CONFIG = os.environ.get("NT_GO2RTC_CONFIG", "/tmp/go2rtc.json")
API = int(os.environ.get("NT_GO2RTC_API", "1984"))
RTSP = int(os.environ.get("NT_GO2RTC_RTSP", "8554"))
LOGIN = re.compile(r"//[^/@\s]+@")


def told(err: BaseException) -> str:
    """What went wrong, without the address that ffmpeg adds to it: a login may be in that."""
    return str(err).split("rtsp://")[0].rstrip(" :'\"") or type(err).__name__


class Own:
    """The user's own go2rtc. It has its usual ports."""

    def __init__(self, options: dict) -> None:
        self.host = str(options.get("go2rtc_address") or "").strip()
        user, password = str(options.get("go2rtc_username") or ""), str(options.get("go2rtc_password") or "")
        self._login = f"{quote(user, safe='')}:{quote(password, safe='')}@" if password else ""
        self.headers = {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()} if password else {}

    def ws(self, stream: str) -> str:
        return f"ws://{self.host}:1984/api/ws?src={quote(stream, safe='')}"

    def rtsp(self, stream: str, what: str = "video") -> str:
        return f"rtsp://{self._login}{self.host}:8554/{quote(stream, safe='')}?{what}"

    def info(self, stream: str) -> dict:
        """Who sends a stream now, and who takes it. (Not for the event loop.)"""
        with urllib.request.urlopen(urllib.request.Request(f"http://{self.host}:1984/api/streams?src={quote(stream, safe='')}", headers=self.headers), timeout=5) as r:
            return json.load(r)


def config(cameras: list[Camera], credentials: Callable[[], Credentials]) -> dict:
    """Of the recorder's cameras that don't come from the user's own go2rtc."""
    cameras = [c for c in cameras if c.channel is not None and not c.own[0]]
    login = credentials() if cameras else None
    who = f"{quote(login.username, safe='')}:{quote(login.password, safe='')}@" if login else ""
    streams = {}
    for c in cameras:
        for name, url in ((c.id, c.low_url), (f"{c.id}_hd", c.high_url)):
            streams[name] = [url.replace("://", f"://{who}", 1) + "#backchannel=0"]
    return {
        "app": {"modules": ["api", "ws", "rtsp", "mp4"]},  # nothing that could start a program or call anywhere else
        "api": {"listen": f"127.0.0.1:{API}"}, "rtsp": {"listen": f"127.0.0.1:{RTSP}"},
        "log": {"level": "warn", "format": "text"}, "streams": streams,
    }  # fmt: skip


class Streams:
    def __init__(self, credentials: Callable[[], Credentials], own: Own | None = None) -> None:
        self._credentials, self.own = credentials, own or Own({})
        self._config: dict = {}
        self._process: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task | None = None
        self.names: dict[str, str] = {}  # what the page calls a stream -> its name in the user's own go2rtc; "": it is the child's

    def ws(self, name: str) -> tuple[str, dict]:
        """-> address, headers"""
        if there := self.names[name]:
            return self.own.ws(there), self.own.headers
        return f"ws://127.0.0.1:{API}/api/ws?src={name}", {}

    def rtsp(self, name: str, what: str = "video") -> str:
        """Its address. A login may be in it, so it must not get into a message (`told`)."""
        if there := self.names.get(name):
            return self.own.rtsp(there, what)
        return f"rtsp://127.0.0.1:{RTSP}/{name}?{what}"

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.returncode is None or not self._config.get("streams")

    async def use(self, cameras: list[Camera]) -> None:
        """These are the cameras now. go2rtc is started again only when a stream is new or gone."""
        new = config(cameras, self._credentials)
        self.names = {name: "" for name in new["streams"]} | {
            name: there for c in cameras if c.own[0] for name, there in zip((c.id, f"{c.id}_hd", f"{c.id}_alt"), (c.own[0], c.own[1] or c.own[0], c.own[2]), strict=True) if there
        } | {c.tap: c.record for c in cameras if c.record_days}  # fmt: skip
        if new == self._config and (not new["streams"] or self._task and not self._task.done()):
            return
        await self.close()
        self._config = new
        if not new["streams"]:
            return
        fd = os.open(CONFIG, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # the login is in it
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(new, f)
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        while True:
            self._process = await asyncio.create_subprocess_exec(
                BINARY, "-config", CONFIG, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                # Nothing of ours: it puts ${NAME} of its surroundings into its settings, where the recorder's own words stand,
                # and among ours is the key to Home Assistant.
                env={"PATH": os.environ.get("PATH", os.defpath)},
            )  # fmt: skip
            async for line in self._process.stdout:  # its messages name the recorder's address, login included
                _LOGGER.log(logging.DEBUG if b" WRN " in line else logging.INFO, "go2rtc: %s", LOGIN.sub("//***@", line.decode("utf-8", "replace").rstrip()))
            code = await self._process.wait()
            _LOGGER.warning("go2rtc ended (%s): started again", code)
            await asyncio.sleep(2)

    async def close(self) -> None:
        task, self._task = self._task, None
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        process, self._process = self._process, None
        if process and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 5)
            except asyncio.TimeoutError:
                process.kill()
