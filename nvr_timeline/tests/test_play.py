"""Playing a recording through the server, against the fake recorder."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
sys.path.insert(0, HERE)

import hls  # noqa: E402
import mp4  # noqa: E402
import play  # noqa: E402
from rig import A_START, Rig, ms, name  # noqa: E402

A, NAME = ms(A_START), name(A_START)


async def starts(rig: Rig, uris: list[str], init: bytes) -> list[int]:
    """When (90 kHz) the pictures of these segments begin."""
    out = []
    for uri in uris:
        r = await rig.client.get(f"/hls/{NAME}/{uri}")
        assert r.status == 200, (uri, await r.text())
        index = mp4.Indexer()
        index.feed(init + await r.read())
        out += [f.t0 for f in index.fragments]
    return out


def test_any_moment_plays_at_once_and_again_after_a_restart(tmp_path):
    async def main():
        async with Rig(tmp_path) as rig:
            status, body = await rig.play(A + 20_000)
            assert status == 200 and body["name"] == NAME and rig.players.busy, body
            st = await rig.ready(NAME, 20.0)
            assert st["codecs"] == "avc1.640033,mp4a.40.2" and st["file_start_ms"] == A
            text = await (await rig.client.get(f"/hls/{NAME}/index.m3u8", params={"c": "c1", "start": "20"})).text()
            uris = [line for line in text.splitlines() if line and not line.startswith("#")]
            assert len(uris) == 59 and uris[0] == "t0-2000.m4s?c=c1" and uris[-1] == "t116000-end.m4s?c=c1" and "TIME-OFFSET=20.000" in text
            init = await (await rig.client.get(f"/hls/{NAME}/init.mp4")).read()
            assert await starts(rig, uris[10:12], init) == [20_500 * 90, 22_500 * 90] and rig.bc.seeks == [datetime(2026, 10, 19, 10, 0, 21)]
            await rig.client.post(f"/api/stop/{NAME}", params={"c": "c1"})
            await asyncio.sleep(0.05)
            assert not rig.players.jobs and not rig.players.busy and rig.bc.stops >= 1 and rig.bc.open == 0
            assert (await rig.client.get(f"/api/status/{NAME}")).status == 404
            # The player goes on asking (the add-on was started again, for example): it begins where the player is.
            await rig.client.get(f"/hls/{NAME}/index.m3u8", params={"c": "c2", "start": "6"})
            assert await (await rig.client.get(f"/hls/{NAME}/init.mp4", params={"c": "c2"})).read() == init
            assert rig.bc.seeks[-1] == datetime(2026, 10, 19, 10, 0, 7) and await starts(rig, [uris[3].replace("c1", "c2")], init) == [6_500 * 90]
            rig.players.reap(time.monotonic() + play.VIEWER_S + 1)
            assert not rig.players.jobs  # nobody asked for anything any more

    asyncio.run(main())


def test_a_goodbye_is_final(tmp_path):
    """An iPhone's own player goes on loading after its page has closed it. The recorder isn't sent after that, away from what is watched now."""

    async def main():
        async with Rig(tmp_path) as rig:

            async def get(path: str, client: str) -> int:
                return (await rig.client.get(f"/hls/{NAME}/{path}", params={"c": client})).status

            await rig.play(A + 20_000, client="old")
            await rig.ready(NAME, 20.0, client="old")
            await rig.client.post(f"/api/stop/{NAME}", params={"c": "old"})
            await asyncio.sleep(0.05)
            asked = len(rig.bc.seeks)
            assert [await get(p, "old") for p in ("index.m3u8", "init.mp4", "t90000-92000.m4s")] == [410] * 3
            assert not rig.players.jobs and len(rig.bc.seeks) == asked
            await rig.play(A + 40_000, client="new")
            await rig.ready(NAME, 40.0, client="new")
            assert [await get("t90000-92000.m4s", "old"), await get("t40000-42000.m4s", "new")] == [410, 200] and len(rig.bc.seeks) == asked + 1

    asyncio.run(main())

def test_a_goodbye_doesn_t_stop_what_somebody_else_is_asking_for(tmp_path):
    """A page that jumps says goodbye and asks again at once; the goodbye may arrive while the recorder is being asked."""

    async def main():
        async with Rig(tmp_path) as rig:
            await rig.play(A + 10_000, client="old")
            await rig.ready(NAME, 10.0, client="old")
            job = rig.players.get(NAME)
            want = job.want

            async def slowly(at_ms):
                await asyncio.sleep(0.1)
                await want(at_ms)

            job.want = slowly
            new = asyncio.create_task(rig.play(A + 90_000, client="new"))
            await asyncio.sleep(0.03)
            await rig.client.post(f"/api/stop/{NAME}", params={"c": "old"})
            assert (await new)[0] == 200 and (await rig.ready(NAME, 90.0, client="new"))["ready"] and rig.players.get(NAME) is job

    asyncio.run(main())


def test_a_jump_is_answered_at_once_and_the_dropped_request_gets_504(tmp_path):
    async def main():
        async with Rig(tmp_path) as rig:
            rig.bc.chunk, rig.bc.pace = 1024, 0.05  # a request waits on the recorder
            await rig.play(A + 60_000)
            await rig.ready(NAME, 60.0)
            dropped = asyncio.ensure_future(rig.client.get(f"/hls/{NAME}/t100000-102000.m4s", params={"c": "c1"}))
            await asyncio.sleep(0.2)
            began = time.monotonic()
            assert (await rig.client.get(f"/hls/{NAME}/t10000-12000.m4s", params={"c": "c1"})).status == 200 and time.monotonic() - began < 3
            r = await dropped
            assert r.status == 504 and (await r.json())["error"] == "superseded"

    asyncio.run(main())


def test_what_can_t_be_played_says_why(tmp_path, monkeypatch):
    monkeypatch.setattr(play, "START_S", 0.3)

    async def main():
        async with Rig(tmp_path) as rig:
            assert await rig.play(A - 3_600_000) == (404, {"error": "no_recording", "message": "The recorder has no recording of this moment"})
            assert (await rig.play(A, channel=9))[0] == (await rig.play(A, stream="ext"))[0] == 400
            assert (await rig.client.get("/hls/1-6-0-01260919999999-00000/index.m3u8")).status == 502
            rig.bc.deaf = 1  # a recorder that is stuck for a moment answers the second time
            assert (await rig.play(A + 5_000))[0] == 200
            await rig.client.post(f"/api/stop/{NAME}", params={"c": "c1"})
            logins = rig.bc.logins
            rig.bc.refuse_login = True
            status, body = await rig.play(A + 5_000)
            assert status == 502 and "refused" in body["message"] and not rig.players.jobs
            assert rig.bc.logins == logins  # and a wrong login isn't tried twice
            other = [{**f, "name": "Mp4Record/2026-10-19/RecS02_100001_100201.mp4"} for f in rig.http.search_files]
            rig.http.answers["Search"] = {"SearchResult": {"File": other}}
            rig.nvr._days.clear()
            status, body = await rig.play(A + 5_000)
            assert status == 502 and "RecS02" in body["message"]  # another model's names: said, not "nothing recorded"

    asyncio.run(main())


def test_the_playlist_covers_the_recording_and_only_its_names_are_taken():
    assert [n for n, _ in hls.plan(7.0, 2.0)] == ["t0-2000.m4s", "t2000-4000.m4s", "t4000-end.m4s"]
    assert sum(s for _, s in hls.plan(1800.0, 3.0)) == 1799 and hls.plan(1.0, 2.0) == [("t0-end.m4s", 2.0)]
    assert hls.parse("t2000-4000.m4s") == (2000, 4000) and hls.parse("t4000-end.m4s") == (4000, None)
    assert [hls.parse(n) for n in ("t4000-2000.m4s", "init.mp4", "t1-2.m4s.x", "../t0-2000.m4s")] == [None] * 4


def test_a_page_tells_why_a_recording_does_not_play(tmp_path, caplog):
    caplog.set_level("INFO")

    async def run():
        async with Rig(tmp_path) as r:
            r.server._view = "this one"
            await r.client.post("/api/trouble", json={"text": "it plays", "fine": True, "view": "another"})
            for n in range(40):
                assert (await r.client.post("/api/trouble", json={"text": f"it stands still\n{n} " + "x" * 2000})).status == 200
            return [(m.levelname, m.getMessage()) for m in caplog.records if "somebody's device" in m.getMessage()]

    levels, told = zip(*asyncio.run(run()))
    assert levels[0] == "INFO" and set(levels[1:]) == {"WARNING"} and told[0].endswith("(its page is from before an update): it plays")
    told = told[1:]
    assert len(told) == 29 and "still 0 xx" in told[0] and max(map(len, told)) < 800, "one line, not endless, and not all day"
