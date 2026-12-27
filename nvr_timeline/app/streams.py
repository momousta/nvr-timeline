"""Live video: go2rtc, as a child of this add-on (v1.11.0, MIT, github.com/AlexxIT/go2rtc).

It holds at most one connection to the recorder per stream, shared by everybody who watches it, and none for a stream that
nobody watches. It only listens inside this container; the page reaches it through server.py.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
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


def config(cameras: list[Camera], login: Credentials) -> dict:
    who = f"{quote(login.username, safe='')}:{quote(login.password, safe='')}@"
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
    def __init__(self, credentials: Callable[[], Credentials]) -> None:
        self._credentials = credentials
        self._config: dict = {}
        self._process: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task | None = None
        self.names: set[str] = set()

    @staticmethod
    def ws(name: str) -> str:
        return f"ws://127.0.0.1:{API}/api/ws?src={name}"

    @staticmethod
    def rtsp(name: str, what: str = "video") -> str:
        return f"rtsp://127.0.0.1:{RTSP}/{name}?{what}"

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    async def use(self, cameras: list[Camera]) -> None:
        """These are the cameras now. go2rtc is started again only when a stream is new or gone."""
        new = config(cameras, self._credentials())
        if new == self._config and self._task and not self._task.done():
            return
        await self.close()
        self._config, self.names = new, set(new["streams"])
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
