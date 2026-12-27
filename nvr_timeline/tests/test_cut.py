"""/api/cut: a part of the recordings, from one moment to another, as one MP4 (cut.py), against the fake recorder."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import sys
import tempfile
import time
from types import SimpleNamespace
from urllib.parse import unquote

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
sys.path.insert(0, HERE)

import cut as C  # noqa: E402
import fake_baichuan as fb  # noqa: E402
import fmp4mux as fm  # noqa: E402
import rig as rig_module  # noqa: E402
from rig import A_START, B_START, ms, name, read_mp4  # noqa: E402

A, B = ms(A_START), ms(B_START)
A_NAME, B_NAME = name(A_START), name(B_START)


class Sound(fb.Recording):
    """A recording whose sound has no holes, as the cameras': an AAC frame every 64 ms."""

    hole = range(0)

    def begins(self, t_s: float) -> int:
        k = int(t_s)
        while k < self.seconds - 1 and k * fb.FPS in self.hole:
            k += 1
        return k

    def stream_from(self, t_s: float, keyframes_only: bool = False) -> bytes:
        out = bytearray()
        for f in range(int(t_s) * fb.FPS, self.seconds * fb.FPS):
            key = f % fb.GOP_FRAMES == 0
            if (keyframes_only and not key) or f in self.hole:
                continue
            out += fb.video_frame(key, fb.US_BASE + f * 100_000, int(self.start.timestamp()) + f // fb.FPS, f)
            for k in sound(f, f + 1):
                out += fb.audio_frame(k)
        return bytes(out)


def sound(f0: int, f1: int) -> list[int]:
    """The AAC frames that begin during video frames f0..f1-1."""
    return [k for k in range(f0 * 100 // 64, f1 * 100 // 64 + 1) if f0 * 100 <= k * 64 < f1 * 100]


class Rig(rig_module.Rig):
    def __init__(self) -> None:
        super().__init__(tempfile.mkdtemp(), Sound)

    async def cut(self, from_ms: float, to_ms: float, channel: int = 6, stream: str = "sub", title: str = "Side Yard") -> dict:
        """Ask for a part, wait for it as the page does; with its file read (`mp4`) when there is one."""
        r = await self.client.post("/api/cut", json={"channel": channel, "stream": stream, "from": round(from_ms), "to": round(to_ms), "title": title})
        body = await r.json()
        assert r.status == 200, body
        seen = [body["progress"]]
        while body["state"] in ("waiting", "reading"):
            await asyncio.sleep(0.02)
            body = await (await self.client.get(f"/api/cut/{body['id']}")).json()
            seen.append(body["progress"])
        body["seen"] = seen
        if body["state"] == "done":
            r = await self.client.get("/" + body["url"])
            data = await r.read()
            assert r.status == 200 and len(data) == body["bytes"] and "attachment" in r.headers["Content-Disposition"]
            body["mp4"] = read_mp4(data)
        await self.closed()
        return body

    async def closed(self) -> None:
        """Every connection to the recorder is closed again (but the players')."""
        for _ in range(50):
            if self.bc.open == len(self.players.jobs):
                return
            await asyncio.sleep(0.02)
        raise AssertionError(f"{self.bc.open} connections left open")


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(C, "RETRY_S", 0.02)
    monkeypatch.setattr(C, "IDLE_S", 1.0)
    monkeypatch.setattr(C, "JUMP_IDLE_S", 0.05)
    monkeypatch.setattr(C, "FILE_END_IDLE_S", {"sub": 0.2, "main": 0.3})


def frames(mp4: dict) -> list[int]:
    """The numbers of the fake's video frames in the file: each is filled with its number, mod 251 (a 0 leaves only the
    NAL's header: zeros at a NAL's end are padding)."""
    return [s[-1] if len(s) > 5 else 0 for s in mp4["tracks"]["vide"]["samples"]]


def check(mp4: dict, runs: list[tuple[int, int]]) -> None:
    """The file holds exactly these runs of frames (first, end), one after the other, with their sound."""
    v, a = mp4["tracks"]["vide"], mp4["tracks"]["soun"]
    n = sum(b - a for a, b in runs)
    assert mp4["tops"] == ["ftyp", "moov", "mdat"]
    assert frames(mp4) == [f % 251 for r in runs for f in range(*r)]
    assert v["durations"] == [9000] * n and v["duration"] == n * 9000 and mp4["duration"] == pytest.approx(n * 100, abs=70)
    assert v["sync"][0] == 1
    want = [k % 251 for r in runs for k in sound(*r)]
    assert [s[-1] for s in a["samples"]] == want
    assert sum(a["durations"]) == pytest.approx(n * 1600, abs=1600)  # as long as the picture: no hole, no drift


# The fake's clock: frame f of a recording is at its start + 0.5 s + f x 0.1 s, a keyframe every 10 frames.
def test_a_part_across_two_recordings_is_one_file_without_a_seam(monkeypatch):
    monkeypatch.setitem(C.PIECE_MS, "sub", 4_000)

    async def main():
        async with Rig() as rig:
            rig.bc.logout_s = 0.2  # the last reader is still logging out when the file is ready
            got = await rig.cut(A + 100_300, B + 20_250)
            assert got["state"] == "done", got
            # From the keyframe before the start (99.5 s) to the last frame before the end (20.2 s).
            check(got["mp4"], [(990, 1200), (0, 198)])
            assert got["seconds"] == 40.8 and got["file"] == "Side Yard 2026-10-19 10-01-41.mp4"
            assert unquote(got["url"]).endswith(got["file"])
            assert got["mp4"]["created"] == (A + 99_500) // 1000 + 2_082_844_800
            assert set(rig.bc.speeds) == {8} and set(rig.bc.starts) == {A_NAME, B_NAME}
            assert rig.bc.logins == 2 and rig.bc.stops == len(rig.bc.starts) == 10
            assert got["seen"] == sorted(got["seen"]) and got["seen"][-1] == 1
            assert os.listdir(rig.exports.folder) == [os.path.basename(next(iter(rig.exports.items.values())).path)]

    asyncio.run(main())


def test_high_comes_in_bursts_and_jumps_between_them():
    async def main():
        async with Rig() as rig:
            rig.bc.burst, rig.bc.tick = 3, 0.6  # waiting for the rest of a 30 s part would take 15 s
            t0 = time.monotonic()
            check((await rig.cut(A + 20_000, A + 50_000, stream="main"))["mp4"], [(190, 495)])
            assert time.monotonic() - t0 < 8
            assert set(rig.bc.speeds) == {1} and rig.bc.logins == 2 and len(rig.bc.starts) == rig.bc.stops <= 20
            # A replay that begins a keyframe or two early or late, and a burst that stops in the middle of a GOP.
            rig.bc.off_by = [0, 0, 1, -1, 2, 0, -2, 1, 1, 1]
            check((await rig.cut(A + 20_000, A + 50_000, stream="main"))["mp4"], [(190, 495)])
            rig.bc.torn = 500
            rig.bc.off_by = [0, 0, 1, 1]
            check((await rig.cut(A + 20_000, A + 50_000, stream="main"))["mp4"], [(190, 495)])
            # To the recording's end, where the last GOP comes later and nothing says that it was the last.
            rig.bc.torn, rig.bc.no_end_marker, rig.bc.tick = 0, True, 0.2
            check((await rig.cut(A + 100_000, A + 125_000, stream="main"))["mp4"], [(990, 1200)])

    asyncio.run(main())


@pytest.mark.parametrize("burst, tick, paced", [(3, 0.0, False), (3, 0.3, False), (5, 0.3, False), (2, 0.3, True)])
@pytest.mark.parametrize("stream", ["sub", "main"])
def test_a_hole_in_a_recording_stays_a_hole(stream, burst, tick, paced):
    async def main():
        async with Rig() as rig:
            rig.bc.burst, rig.bc.tick, rig.bc.paces_holes = burst, tick, paced
            rig.bc.recordings[name(A_START, 6, stream)].hole = range(300, 400)  # 10 s the NVR never got
            got = await rig.cut(A + 20_000, A + 50_000, stream=stream)
            v, a = got["mp4"]["tracks"]["vide"], got["mp4"]["tracks"]["soun"]
            assert frames(got["mp4"]) == [f % 251 for f in (*range(190, 300), *range(400, 495))]
            assert v["durations"] == [9000] * 109 + [9000 * 101] + [9000] * 95
            assert [s[-1] for s in a["samples"]] == [k % 251 for k in sound(190, 300) + sound(400, 495)]
            assert sum(a["durations"]) == pytest.approx(305 * 1600, abs=1600) and sorted(a["durations"])[-2] == 1024

    asyncio.run(main())


def test_the_whole_of_a_recording_and_its_very_end():
    async def main():
        async with Rig() as rig:
            check((await rig.cut(A - 5_000, B + 450))["mp4"], [(0, 1200)])  # (B's first frame is at B + 0.5 s)
            # The NVR often doesn't say that a recording is over: it goes quiet.
            rig.bc.no_end_marker = True
            t0 = time.monotonic()
            check((await rig.cut(B + 117_000, B + 300_000))["mp4"], [(1160, 1200)])
            assert time.monotonic() - t0 < 0.9

    asyncio.run(main())


def test_what_was_just_recorded_is_waited_for_and_then_listed_once(monkeypatch):
    monkeypatch.setattr(C, "FILED_MS", 600)
    monkeypatch.setattr("reolink.FILED_MS", 600)

    async def main():
        async with Rig() as rig:
            live, now = ms(rig.live_start), time.time() * 1000
            await rig.nvr.find(7, "sub", round(now))  # the page opened this camera: a list from before the part's end
            asked = rig.nvr.searches
            got = await rig.cut(now - 30_000, now, channel=7)
            assert got["state"] == "done" and time.time() * 1000 >= now + 600
            assert rig.nvr.searches - asked <= 2  # (one a day: just after midnight the part touches two)
            first = int((round(now) - 30_000 - live - 500) // 1000 * 10)  # the keyframe before the start
            check(got["mp4"], [(first, 850)])  # to all that is on disk: 85 s
            await rig.cut(now - 60_000, now - 40_000, channel=7)
            assert rig.nvr.searches - asked <= 2  # that list still serves

    asyncio.run(main())


def test_a_camera_that_sends_only_keyframes_at_that_speed_is_read_slower():
    async def main():
        async with Rig() as rig:
            rig.bc.thins_at = 8
            got = await rig.cut(A + 10_000, A + 40_000)
            check(got["mp4"], [(90, 395)])
            assert rig.bc.speeds == [8, 2]

    asyncio.run(main())


def test_an_ignored_seek_and_a_dropped_connection_are_tried_again(monkeypatch):
    monkeypatch.setitem(C.PIECE_MS, "sub", 8_000)

    async def main():
        async with Rig() as rig:
            rig.bc.ignore_seek_once = True  # the replay starts at the file's start
            check((await rig.cut(A + 60_000, A + 90_000))["mp4"], [(590, 895)])
            rig.bc.drop_after_chunks = 4
            check((await rig.cut(A + 60_000, A + 90_000))["mp4"], [(590, 895)])
            # The NVR's port doesn't answer once (it restarts, or has too many connections).
            creds, asked = rig.credentials, []

            def once_wrong():
                asked.append(1)
                c = creds()
                return dataclasses.replace(c, bc_port=1) if len(asked) == 1 else c

            rig.cutter._credentials = once_wrong
            check((await rig.cut(A + 60_000, A + 64_000))["mp4"], [(590, 635)])
            assert len(asked) == 2
            rig.bc.refuse_login = True
            got = await rig.cut(A + 60_000, A + 90_000)
            assert got["state"] == "error" and got["message"] and "url" not in got
            assert len(os.listdir(rig.exports.folder)) == 3  # nothing half-made stays

    asyncio.run(main())


def test_one_at_a_time_and_cancel():
    async def main():
        async with Rig() as rig:
            rig.bc.pace = 0.03
            ask = {"channel": 6, "from": A, "to": A + 100_000}
            one, two = [await (await rig.client.post("/api/cut", json=ask)).json() for _ in range(2)]
            await asyncio.sleep(0.4)
            now = [(await (await rig.client.get(f"/api/cut/{c['id']}")).json()) for c in (one, two)]
            assert [c["state"] for c in now] == ["reading", "waiting"] and now[1]["progress"] == 0
            assert rig.cutter.busy
            for c in (one, two):
                assert (await rig.client.post(f"/api/cut/{c['id']}/cancel")).status == 200
            await asyncio.sleep(0.2)
            now = [(await (await rig.client.get(f"/api/cut/{c['id']}")).json()) for c in (one, two)]
            assert [c["state"] for c in now] == ["cancelled", "cancelled"] and not rig.cutter.busy
            await rig.closed()
            assert os.listdir(rig.exports.folder) == [] and rig.bc.stops == len(rig.bc.starts) == 2
            rig.bc.pace = 0
            assert (await rig.cut(A + 5_000, A + 9_000))["state"] == "done"  # the next one isn't held up

    asyncio.run(main())


def test_nothing_stays_behind_when_it_is_cancelled_while_the_file_is_put_together(monkeypatch):
    copy = C.shutil.copyfileobj

    def slowly(*a):
        time.sleep(0.4)
        copy(*a)

    monkeypatch.setattr(C.shutil, "copyfileobj", slowly)

    async def main():
        async with Rig() as rig:
            cut = rig.cutter.start(6, "sub", A + 5_000, A + 15_000, "x")
            while not any(n.endswith(".mp4") for n in (os.listdir(rig.exports.folder) if os.path.isdir(rig.exports.folder) else [])):
                await asyncio.sleep(0.01)
            rig.cutter.cancel(cut.id)
            await asyncio.sleep(0)
            rig.cutter.cancel(cut.id)  # an impatient second tap
            await asyncio.gather(cut.task, return_exceptions=True)
            assert cut.state == "cancelled" and cut.pieces == []  # with their frames
            await asyncio.sleep(0.6)
            assert os.listdir(rig.exports.folder) == []

    asyncio.run(main())


def test_whatever_goes_wrong_is_said():
    async def main():
        async with Rig() as rig:
            async def broken(*a):
                raise KeyError("x")

            rig.nvr.between = broken
            got = await rig.cut(A, A + 5_000)
            assert got["state"] == "error" and got["message"] == "Something went wrong (KeyError)."

    asyncio.run(main())


def test_nothing_recorded_and_bad_questions():
    async def main():
        async with Rig() as rig:
            got = await rig.cut(A - 600_000, A - 500_000)
            assert got["state"] == "error" and got["message"] == "The recorder has no recording of that part."
            for bad, status in (
                ({"channel": 6}, 400),
                ({"channel": 6, "from": A + 5, "to": A}, 400),
                ({"channel": 6, "stream": "ext", "from": A, "to": A + 1000}, 400),
                ({"channel": 6, "from": A, "to": A + 3_602_000}, 413),
                ({"channel": 6, "stream": "main", "from": A, "to": A + 902_000}, 413),
            ):
                r = await rig.client.post("/api/cut", json=bad)
                assert r.status == status, bad
            assert "15 minutes" in (await r.json())["message"]
            assert (await rig.client.get("/api/cut/nothing")).status == 404

    asyncio.run(main())


def test_a_camera_on_its_side_and_the_player_s_own_clock():
    async def main():
        async with Rig() as rig:
            rig.cutter.rotations[6] = 90
            r = await rig.client.post("/api/play", json={"channel": 6, "stream": "sub", "time": A + 30_000})
            assert r.status == 200
            for _ in range(100):
                if C.player_clock(rig.players, A_NAME):
                    break
                await asyncio.sleep(0.02)
            us, ms = C.player_clock(rig.players, A_NAME)
            f = ((us - fb.US_BASE) % C.WRAP) / 100_000
            assert ms == A + 500 + f * 100  # the same moment the cut's own clock gives this frame
            rig.cutter._clock_of = lambda name: (us, ms + 300)  # as if the player's keyframe had said a little more
            got = await rig.cut(A + 40_000, A + 50_000)
            check(got["mp4"], [(390, 492)])  # keyframes at .8 now: the one at 39.8 s, to the last frame before 50.0
            assert got["mp4"]["tracks"]["vide"]["matrix"] == fm.TURNS[90]

    asyncio.run(main())


def test_a_disk_that_is_nearly_full_takes_no_long_part(monkeypatch):
    async def main():
        async with Rig() as rig:
            monkeypatch.setattr("server.shutil.disk_usage", lambda _: SimpleNamespace(free=1_100_000_000))
            r = await rig.client.post("/api/cut", json={"channel": 6, "stream": "main", "from": A, "to": A + 60_000})
            assert r.status == 507 and "too full" in (await r.json())["message"]
            assert (await rig.cut(A + 5_000, A + 9_000))["state"] == "done"

    asyncio.run(main())
