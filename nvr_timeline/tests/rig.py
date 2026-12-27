"""The add-on's server with a fake recorder behind it (its HTTP API and its own protocol), and an MP4 reader for the checks.

The recordings: channel 6 has A (2 minutes) and then B (2 minutes) on 2026-10-19, in Low and (A) in High; channel 7 one that is
being written (it began 90 s ago, 85 s are on disk).
"""

from __future__ import annotations

import asyncio
import os
import struct
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
sys.path.insert(0, HERE)

import cut as C  # noqa: E402
from alerts import Alerts  # noqa: E402
import fake_baichuan as fb  # noqa: E402
import fakes  # noqa: E402
from discover import Camera  # noqa: E402
from events import Events  # noqa: E402
from exports import Exports  # noqa: E402
from first import FirstStart  # noqa: E402
from home import Home  # noqa: E402
from others import Others  # noqa: E402
from play import Players  # noqa: E402
from reolink import NvrClient, load_credentials  # noqa: E402
from replay import ReplayJob  # noqa: E402
from server import Server  # noqa: E402
from settings import Settings  # noqa: E402
from shots import Shots  # noqa: E402
from timeline import Timeline  # noqa: E402

A_START = datetime(2026, 10, 19, 15, 0, 1)  # UTC; 10:00:01 at the recorder (UTC-5)
B_START = A_START + timedelta(seconds=120)


def ms(d: datetime) -> int:
    return int(d.replace(tzinfo=timezone.utc).timestamp() * 1000)


def name(utc: datetime, channel: int = 6, stream: str = "sub") -> str:
    return f"{1 if stream == 'sub' else 0}-{channel}-0-01{utc:%y}{utc.month - 1:02d}{utc:%d%H%M%S}-00000"


def listed(utc: datetime, seconds: int, channel: int = 6, stream: str = "sub") -> dict:
    """How the recorder lists it."""
    parts = lambda d: (d.year, d.month, d.day, d.hour, d.minute, d.second)  # noqa: E731
    local = utc - timedelta(hours=5)
    return fakes.search_entry(name(utc, channel, stream), parts(local), parts(local + timedelta(seconds=seconds)), parts(utc))


class Rig:
    def __init__(self, folder, recording=fb.Recording) -> None:
        self.folder = str(folder)
        self.live_start = (datetime.now(timezone.utc) - timedelta(seconds=90)).replace(microsecond=0, tzinfo=None)
        self.what = [(A_START, 120, 6, "sub"), (B_START, 120, 6, "sub"), (self.live_start, 85, 7, "sub"), (A_START, 120, 6, "main")]
        self.http = fakes.FakeNvr([listed(*w) for w in self.what])
        recs = {name(d, c, s): recording(d.replace(tzinfo=timezone.utc), n) for d, n, c, s in self.what}
        self.bc = fb.FakeBaichuan(recs, fakes.USERNAME, fakes.PASSWORD)
        self.closing: list = []  # what a test opened besides

    async def __aenter__(self) -> "Rig":
        self._http = TestServer(self.http.app)
        await self._http.start_server()
        opts = fakes.options(self._http.host, self._http.port, await self.bc.start())
        self.credentials = lambda: load_credentials(opts)
        self.nvr = NvrClient(lambda: self.credentials())
        await self.nvr.start()
        self.players = Players(self.nvr, lambda rec: ReplayJob(rec, self.credentials, self.credentials().bc_port, self.nvr.cached_offset()))
        self.exports = Exports(os.path.join(self.folder, "exports"))
        self.cutter = C.Cutter(self.nvr, lambda: self.credentials(), self.exports, {}, lambda n: C.player_clock(self.players, n))
        kept = Path(self.folder) / "timeline"
        timeline, events = Timeline(kept, 30, 0, None, str), Events(kept, 30, 0, self.nvr, lambda: self.credentials(), None)
        home, settings = Home(), Settings(Path(self.folder) / "settings.json")
        shots = Shots(Path(self.folder) / "media")
        others = Others(home, settings, timeline, events, shots, 10**9)
        alerts = Alerts(home, settings, lambda: self.credentials(), shots, str)
        self.server = Server("test", "", self.nvr, None, None, None, self.exports, timeline, events, self.players, self.cutter, others, alerts, FirstStart(home, opts, self.nvr))
        self.server.cameras = [Camera(f"ch{c}", c, f"Camera {c}", True, (896, 512), (3840, 2160), "", "") for c in (6, 7)]
        self.client = TestClient(TestServer(self.server.app()))
        await self.client.start_server()
        return self

    async def __aexit__(self, *_exc) -> None:
        for close in self.closing:
            await close()
        await self.cutter.close()
        await self.client.close()
        await self.players.close()
        await self.nvr.close()
        await self._http.close()
        await self.bc.close()

    async def play(self, t_ms: float, client: str = "c1", channel: int = 6, stream: str = "sub") -> tuple[int, dict]:
        r = await self.client.post("/api/play", json={"channel": channel, "stream": stream, "time": round(t_ms), "client": client})
        return r.status, await r.json()

    async def ready(self, rec: str, target_s: float, client: str = "c1") -> dict:
        for _ in range(500):
            st = await (await self.client.get(f"/api/status/{rec}", params={"c": client, "t": str(target_s)})).json()
            if st.get("ready"):
                return st
            await asyncio.sleep(0.01)
        raise AssertionError(f"never ready: {st}")


# ── an MP4 reader for the checks ──
def _boxes(buf: bytes, start: int, end: int):
    i = start
    while i < end:
        size, typ = struct.unpack_from(">I4s", buf, i)
        yield typ.decode(), i, size
        i += size


def _child(buf: bytes, start: int, end: int, path: list[str]) -> tuple[int, int]:
    for typ, i, size in _boxes(buf, start, end):
        if typ == path[0]:
            return (i, size) if len(path) == 1 else _child(buf, i + 8, i + size, path[1:])
    raise AssertionError(f"no {path[0]}")


def _full(buf: bytes, at: tuple[int, int]) -> tuple[int, int]:
    """(payload start after version/flags, end)."""
    return at[0] + 12, at[0] + at[1]


def read_mp4(data: bytes) -> dict:
    tops = [t for t, _i, _s in _boxes(data, 0, len(data))]
    moov_i, moov_s = _child(data, 0, len(data), ["moov"])
    p, _ = _full(data, _child(data, moov_i + 8, moov_i + moov_s, ["mvhd"]))
    created, _mod, scale, duration = struct.unpack_from(">IIII", data, p)
    tracks = {}
    for typ, ti, ts in _boxes(data, moov_i + 8, moov_i + moov_s):
        if typ != "trak":
            continue
        handler = data[_child(data, ti + 8, ti + ts, ["mdia", "hdlr"])[0] + 16 : _child(data, ti + 8, ti + ts, ["mdia", "hdlr"])[0] + 20]
        kp, _ = _full(data, _child(data, ti + 8, ti + ts, ["tkhd"]))
        matrix = struct.unpack_from(">9I", data, kp + 36)
        mp, _ = _full(data, _child(data, ti + 8, ti + ts, ["mdia", "mdhd"]))
        timescale, mdur = struct.unpack_from(">II", data, mp + 8)
        si, ss = _child(data, ti + 8, ti + ts, ["mdia", "minf", "stbl"])

        def table(name, width=1, si=si, ss=ss):
            p, _ = _full(data, _child(data, si + 8, si + ss, [name]))
            n = struct.unpack_from(">I", data, p)[0]
            return [struct.unpack_from(">" + "I" * width, data, p + 4 + k * 4 * width) for k in range(n)]

        durations = [d for n, d in table("stts", 2) for _ in range(n)]
        sp, _ = _full(data, _child(data, si + 8, si + ss, ["stsz"]))
        count = struct.unpack_from(">I", data, sp + 4)[0]
        sizes = list(struct.unpack_from(f">{count}I", data, sp + 8))
        chunks = [c for (c,) in table("stco")]
        stsc = table("stsc", 3)
        offsets = []
        k = 0
        for ci, off in enumerate(chunks, 1):
            per = [n for first, n, _d in stsc if first <= ci][-1]
            for _ in range(per):
                offsets.append(off)
                off += sizes[k]
                k += 1
        try:
            sync = [s for (s,) in table("stss")]
        except AssertionError:
            sync = None
        tracks[handler.decode()] = {
            "timescale": timescale,
            "duration": mdur,
            "durations": durations,
            "samples": [data[o : o + s] for o, s in zip(offsets, sizes, strict=True)],
            "sync": sync,
            "entry": data[si : si + ss],
            "matrix": matrix,
        }
    return {"tops": tops, "created": created, "scale": scale, "duration": duration, "tracks": tracks}
