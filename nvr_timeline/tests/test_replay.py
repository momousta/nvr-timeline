"""Tests for the replay engine (ReplayJob) against the fake recorder."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
sys.path.insert(0, HERE)

import fake_baichuan as fb  # noqa: E402
import mp4  # noqa: E402
import replay as R  # noqa: E402
from play import Players  # noqa: E402
from reolink import Credentials, Recording  # noqa: E402
from replay import ReplayJob, Span, Superseded, merge_spans, split_span  # noqa: E402

START = datetime(2026, 10, 19, 15, 0, 1, tzinfo=timezone.utc)
START_MS = int(START.timestamp() * 1000)
NAME = "1-7-0-01260919150001-00000"


def _rec(seconds=300):
    return Recording(NAME, 7, "sub", START_MS, START_MS + seconds * 1000, 0)


def _factory(port):
    return lambda rec: ReplayJob(rec, lambda: Credentials("127.0.0.1", 80, False, "admin", "pw", port), port, -5 * 3600)


async def _job(fn, seconds=300):
    fake = fb.FakeBaichuan({NAME: fb.Recording(START, seconds)})
    port = await fake.start()
    job = _factory(port)(_rec(seconds))
    try:
        return await fn(job, fake)
    finally:
        await job.close()
        await fake.close()


async def _manager(fn, seconds=300):
    fake = fb.FakeBaichuan({NAME: fb.Recording(START, seconds)})
    port = await fake.start()
    mgr = Players(None, _factory(port))
    try:
        return await fn(mgr, fake)
    finally:
        await mgr.close()
        await fake.close()


def _consistent(job):
    assert job.held_bytes == sum(g.nbytes for g in job.gops.values())
    for span in merge_spans(job.spans + ([job._session_span] if job._session_span else [])):
        keys = [k for k in job.gops if span.start_ms <= k < span.end_ms]
        assert keys, span
        for k in sorted(keys)[:-1]:
            assert job.gops[k].end_ms in job.gops, (span, k)  # no holes inside a span


def _fragment_t0(job, gops):
    idx = mp4.Indexer()
    idx.feed(job.muxer.init_segment() + job.segment(gops, 1))
    return idx.fragments[0].t0


def test_segments_from_a_moment_then_onwards_then_far_away():
    async def body(job, fake):
        await job.start(120_000)
        gops = await job.ensure(120_000, 122_000)
        # Keyframes on whole seconds; their truncated second is placed in its middle.
        assert [g.start_ms for g in gops] == [120_500, 121_500]
        assert all(len(g.video) == 10 for g in gops) and all(g.audio for g in gops)
        assert job.muxer.codecs == "avc1.640033,mp4a.40.2" and (job.muxer.width, job.muxer.height) == (896, 512)
        assert _fragment_t0(job, gops) == 120_500 * 90
        nxt = await job.ensure(122_000, 124_000)
        assert [g.start_ms for g in nxt] == [122_500, 123_500] and job.seeks == 1
        far = await job.ensure(260_000, 262_000)  # past the 32-bit wrap of the recording clock
        assert [g.start_ms for g in far] == [260_500, 261_500] and job.seeks == 2
        assert fake.seeks[-1] == datetime(2026, 10, 19, 10, 4, 21)  # 260 s after 10:00:01, local time
        back = await job.ensure(121_000, 123_000)  # held from the first replay: no new seek
        assert [g.start_ms for g in back] == [121_500, 122_500] and job.seeks == 2
        st = job.status(120.0)
        assert st["ready"] and st["codecs"]

    asyncio.run(_job(body))


def test_the_last_segment_runs_to_the_end_of_the_recording():
    async def body(job, fake):
        await job.start(54_000)
        gops = await job.ensure(54_000, None)
        assert gops[0].start_ms == 54_500 and gops[-1].start_ms == 59_500
        assert job.covered(57_000, None)

    asyncio.run(_job(body, seconds=60))


def test_a_recording_that_just_goes_quiet_at_its_end_is_over(monkeypatch):
    """Its last seconds used to wait 15 s for more: the picture stood still at every full and half hour."""
    monkeypatch.setattr(R, "END_IDLE_S", {"sub": 0.2, "main": 0.2})

    async def body(job, fake):
        fake.no_end_marker = True
        await job.start(54_000)
        t0 = time.monotonic()
        gops = await job.ensure(56_000, None)
        assert [g.start_ms for g in gops] == [56_500, 57_500, 58_500, 59_500] and time.monotonic() - t0 < 2
        assert job.covered(57_000, None)

    asyncio.run(_job(body, seconds=60))


def test_running_far_ahead_lets_the_nvr_go_and_resumes_on_demand():
    async def body(job, fake):
        job.ahead_ms = 5_000
        await job.start(10_000)
        await job.ensure(10_000, 12_000)
        for _ in range(100):
            if job.state == "idle":
                break
            await asyncio.sleep(0.02)
        assert job.state == "idle" and fake.stops >= 1  # stopped about 5 s ahead
        held = job.available_to(10_500)
        gops = await job.ensure(held + 2_000, held + 4_000)  # just past it: resumed where it stopped
        assert gops and job.seeks == 2
        assert job.covered(10_000, held + 4_000)  # one continuous stretch

    asyncio.run(_job(body))


def test_spans():
    assert [(s.start_ms, s.end_ms) for s in merge_spans([Span(5, 9), Span(0, 5), Span(20, 30)])] == [(0, 9), (20, 30)]
    keys = [1000, 2000, 3000, 4000, 5000]
    span = Span(800, 5900, eof=True)
    assert split_span(span, keys, set()) == [span]
    assert split_span(span, keys, {3000}) == [Span(800, 3000), Span(4000, 5900, True)]
    assert split_span(span, keys, {1000, 2000}) == [Span(3000, 5900, True)]
    assert split_span(span, keys, {5000}) == [Span(800, 5000)]
    assert split_span(span, keys, set(keys)) == []
    assert split_span(Span(6000, 9000), keys, {1000}) == [Span(6000, 9000)]


def test_a_lost_connection_is_not_the_end():
    async def body(job, fake):
        fake.drop_after_chunks = 4  # about 5 s of this recording
        await job.start(10_000)
        for t in range(10_000, 24_000, 2_000):  # played on, across the cut
            gops = await job.ensure(t, t + 2_000)
            assert [g.start_ms for g in gops] == [t + 500, t + 1_500]
        assert fake.logins == 2 and job.seeks == 2  # connected again, resumed where it stopped
        assert not any(s.eof for s in job.spans)
        assert job.covered(10_000, 24_000)
        _consistent(job)

    asyncio.run(_job(body))


def test_memory_stays_within_budget_and_evicted_parts_come_back(monkeypatch):
    monkeypatch.setattr(R, "KEEP_MS", 3_000)

    async def body(job, fake):
        job.max_bytes = 60_000  # about 20 GOPs of the fake recording
        job.ahead_ms = 10_000
        await job.start(0)
        for t in range(0, 62_000, 2_000):  # watched for a minute
            gops = await job.ensure(t, t + 2_000)
            assert [g.start_ms for g in gops] == [t + 500, t + 1_500]
            assert job.held_bytes <= job.max_bytes
        assert 500 not in job.gops and 58_500 in job.gops
        assert not job.covered(0, 2_000)
        _consistent(job)
        again = await job.ensure(0, 2_000)
        assert [g.start_ms for g in again] == [500, 1_500] and job.seeks >= 2
        _consistent(job)

    asyncio.run(_job(body))


def test_a_new_moment_of_a_playing_recording_seeks_there():
    async def body(mgr, fake):
        job = await mgr._ensure(_rec(), 10_000, None)
        await job.ensure(10_000, 12_000)
        assert await mgr._ensure(_rec(), 200_000, None) is job and job.seeks == 2
        for _ in range(200):
            if job.status(200.0)["ready"]:
                break
            await asyncio.sleep(0.01)
        assert job.status(200.0)["ready"]
        await mgr._ensure(_rec(), 11_000, None)  # held already: no new seek
        assert job.seeks == 2
        assert job.max_bytes == 150_000_000  # alone: the most a replay may hold
        mgr.release(job, None)
        await asyncio.sleep(0.05)
        assert mgr.get(NAME) is None and job.state == "cancelled" and fake.stops >= 1

    asyncio.run(_manager(body))


def test_a_revived_job_starts_with_its_init_segment():
    async def body(mgr, fake):
        job = await mgr._ensure(_rec(), None, None)
        assert job.seeks == 0
        job.demand_ms = 50_000
        init = await job.init_segment(5)
        assert b"avc1" in init and fake.seeks == [datetime(2026, 10, 19, 10, 0, 51)]

    asyncio.run(_manager(body))


def test_replays_share_one_memory_budget():
    async def body(mgr, fake):
        names = [f"1-{c}-0-01260919150001-00000" for c in range(8)]
        for c, name in enumerate(names):
            await mgr._ensure(Recording(name, c, "sub", START_MS, START_MS + 300_000, 0), None, None)
        assert {j.max_bytes for j in mgr.jobs.values()} == {75_000_000}
        mgr.release(mgr.jobs[names[0]], None)
        assert {j.max_bytes for j in mgr.jobs.values()} == {600_000_000 // 7}

    asyncio.run(_manager(body))


def test_a_recording_that_grew_plays_on():
    async def body(mgr, fake):
        short = Recording(NAME, 7, "sub", START_MS, START_MS + 20_000, 0)  # searched while 20 s long
        job = await mgr._ensure(short, 15_000, None)
        gops = await job.ensure(16_000, None)  # its last segment: to the end the NVR had then
        assert gops and job.covered(16_000, None)
        fake.recordings[NAME].seconds = 60  # recorded on meanwhile
        assert await mgr._ensure(_rec(60), 40_000, None) is job and job.duration_s == 60
        assert not job.covered(30_000, 32_000)  # no longer "to the end"
        gops = await job.ensure(40_000, 42_000)
        assert [g.start_ms for g in gops] == [40_500, 41_500]

    asyncio.run(_manager(body, seconds=20))


def test_a_moment_is_asked_from_the_start_of_its_segment():
    async def body(job, fake):
        await job.start(121_300)
        assert fake.seeks == [datetime(2026, 10, 19, 10, 2, 1)]  # 120 s after 10:00:01: its 2 s segment
        for _ in range(200):
            if job.status(121.3)["ready"]:
                break
            await asyncio.sleep(0.01)
        assert job.status(121.3)["ready"]
        gops = await job.ensure(120_000, 122_000)  # the player's first request: no second seek
        assert [g.start_ms for g in gops] == [120_500, 121_500] and job.seeks == 1
        assert job._need(121_900) == 123_900 and job._need(120_000) == 122_000

    asyncio.run(_job(body))


def test_the_main_stream_is_asked_again_every_few_seconds():
    async def body(fake, port):
        rec = Recording("0" + NAME[1:], 7, "main", START_MS, START_MS + 120_000, 0)
        job = _factory(port)(rec)
        try:
            await job.start(0)
            for t in range(0, 30_000, 3_000):  # watched for 30 s
                gops = await job.ensure(t, t + 3_000)
                assert [g.start_ms for g in gops] == [t + 500, t + 1_500, t + 2_500]
            assert 6 <= job.seeks <= 10  # a fresh replay about every 4 s of video, and no more
            assert len(merge_spans(job.spans + ([job._session_span] if job._session_span else []))) == 1
            _consistent(job)
        finally:
            await job.close()

    async def run():
        fake = fb.FakeBaichuan({"0" + NAME[1:]: fb.Recording(START, 120)}, chunk=1024)
        fake.pace = 0.01  # about 30x real time, in small steps
        port = await fake.start()
        try:
            await body(fake, port)
        finally:
            await fake.close()

    asyncio.run(run())


def test_a_seek_is_not_held_up_by_the_request_the_player_dropped():
    """hls.js aborts its pending request when the viewer seeks, but behind the proxies that request stays open.
    It must not drag the NVR back: before, the two took turns moving the NVR until one timed out (25 s)."""

    async def run():
        fake = fb.FakeBaichuan({NAME: fb.Recording(START, 300)}, chunk=1024)
        fake.pace = 0.05  # slow enough that a request waits on the NVR
        port = await fake.start()
        job = _factory(port)(_rec())
        try:
            await job.start(200_000)
            await job.ensure(200_000, 202_000)
            stale = asyncio.create_task(job.ensure(240_000, 242_000, timeout=8))  # the edge of the buffer
            await asyncio.sleep(0.05)
            t0 = asyncio.get_running_loop().time()
            gops = await job.ensure(10_000, 12_000, timeout=8)  # the viewer seeks back
            took = asyncio.get_running_loop().time() - t0
            assert [g.start_ms for g in gops] == [10_500, 11_500] and took < 3, took
            try:
                await stale
                raise AssertionError("the dropped request was answered")
            except Superseded:
                pass
            assert job.seeks <= 3  # start, maybe the stale one's, the seek: no ping-pong
            later = await job.ensure(12_000, 14_000, timeout=8)  # and it plays on from there
            assert [g.start_ms for g in later] == [12_500, 13_500]
        finally:
            await job.close()
            await fake.close()

    asyncio.run(run())


def test_a_jump_a_little_ahead_starts_the_replay_there():
    """Waiting for the running replay to get 20 s further took 8 s."""

    async def body(job, fake):
        fake.pace = 0.05
        await job.start(100_000)
        await job.ensure(100_000, 102_000)
        gops = await job.ensure(122_000, 124_000)
        assert [g.start_ms for g in gops] == [122_500, 123_500] and job.seeks == 2
        assert fake.seeks[-1] == datetime(2026, 10, 19, 10, 2, 3)  # 122 s after 10:00:01

    asyncio.run(_job(body))


def test_a_replay_that_only_repeats_what_is_held_is_not_waited_for():
    """The start of a part was moved back a little, then its end past what was held: 7 s until that played."""

    async def body(job, fake):
        job.ahead_ms = 20_000
        await job.start(60_000)
        while job.state != "idle":
            await asyncio.sleep(0.01)
        held = job.available_to(60_500)
        assert held >= 80_000
        fake.pace = 0.05
        await job.ensure(58_000, 60_000)
        while job._session_span is None or job._session_span.end_ms < 60_500:
            await asyncio.sleep(0.01)
        t = held // 2000 * 2000 + 2000
        t0 = time.monotonic()
        gops = await job.ensure(t, t + 2_000)
        assert gops[0].start_ms == t + 500 and job.seeks == 3 and time.monotonic() - t0 < 1.5

    asyncio.run(_job(body))


def test_a_request_the_replay_is_about_to_reach_still_gets_answered():
    async def run():
        fake = fb.FakeBaichuan({NAME: fb.Recording(START, 300)}, chunk=1024)
        fake.pace = 0.01
        port = await fake.start()
        job = _factory(port)(_rec())
        try:
            await job.start(100_000)
            first = asyncio.create_task(job.ensure(104_000, 106_000, timeout=8))
            await asyncio.sleep(0)
            second = await job.ensure(106_000, 108_000, timeout=8)  # a player asking for two at once
            assert [g.start_ms for g in await first] == [104_500, 105_500]
            assert [g.start_ms for g in second] == [106_500, 107_500] and job.seeks == 1
        finally:
            await job.close()
            await fake.close()

    asyncio.run(run())
