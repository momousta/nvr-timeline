"""Tests for the Reolink HTTP client and the time/recording helpers."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
sys.path.insert(0, HERE)

import fakes  # noqa: E402
import reolink  # noqa: E402

NAME = "1-7-0-01260919150001-00000"  # UTC 2026-10-19 15:00:01 (month counted from 0)
START_MS = int(datetime(2026, 10, 19, 15, 0, 1, tzinfo=timezone.utc).timestamp() * 1000)


def test_names_carry_the_utc_start():
    assert reolink.utc_from_name(NAME) == datetime(2026, 10, 19, 15, 0, 1, tzinfo=timezone.utc)
    assert reolink.utc_from_name("bad") is None
    assert reolink.stream_of(NAME) == "sub" and reolink.stream_of("0-7-0-01260919150001-00000") == "main"
    assert reolink.channel_of(NAME) == 7


def test_search_entry_to_recording():
    f = fakes.search_entry(NAME, (2026, 10, 19, 10, 0, 1), (2026, 10, 19, 10, 30, 1), (2026, 10, 19, 15, 0, 1), 250_000_000)
    rec = reolink.parse_search_file(f, 7, "sub", -5 * 3600)
    assert rec == reolink.Recording(NAME, 7, "sub", START_MS, START_MS + 1_800_000, 250_000_000)
    del f["PlaybackTime"]
    assert reolink.parse_search_file(f, 7, "sub", -5 * 3600).start_ms == START_MS  # from the name
    odd = dict(f, name="1-7-0-99999999999999-00000")  # no time in the name: local time minus the NVR offset
    assert reolink.parse_search_file(odd, 7, "sub", -5 * 3600).start_ms == START_MS
    assert reolink.parse_search_file({"name": "../etc"}, 7, "sub", 0) is None


def test_pick_recording():
    a = reolink.Recording("1-7-0-01260919150001-00000", 7, "sub", 0, 1_800_000, 0)
    b = reolink.Recording("1-7-0-01260919153001-00000", 7, "sub", 1_800_000, 3_600_000, 0)
    late = reolink.Recording("1-7-0-01260919160001-00000", 7, "sub", 3_700_000, 5_000_000, 0)
    assert reolink.pick_recording([b, a, a], 900_000) == a
    assert reolink.pick_recording([a, b], 1_800_000) == b
    assert reolink.pick_recording([a, b, late], 3_650_000) == late  # in a gap: the next one within 2 min
    assert reolink.pick_recording([a, b, late], 5_200_000) is None
    assert reolink.pick_recording([a], 2_000_000) is None
    assert reolink.pick_recording([], 5) is None


def test_a_moment_at_the_end_of_a_file_starts_the_next_one():
    # 09:30:00-10:00:01 and 10:00:01-10:30:01: 10:00:00 is in the last second of the first file.
    first = reolink.Recording("1-7-0-01260919143000-00000", 7, "sub", 0, 1_801_000, 0)
    second = reolink.Recording("1-7-0-01260919150001-00000", 7, "sub", 1_801_000, 3_601_000, 0)
    assert reolink.pick_recording([first, second], 1_800_000) == second
    assert reolink.pick_recording([first, second], 1_790_000) == first  # 11 s before the end: stay
    assert reolink.pick_recording([first], 1_800_000) == first  # nothing after it (still recording)
    gap = reolink.Recording("1-7-0-01260919151001-00000", 7, "sub", 1_830_000, 3_601_000, 0)
    assert reolink.pick_recording([first, gap], 1_800_000) == first  # the next one starts too late


@pytest.fixture
def noon(monkeypatch):
    """Now, with the recorder's clock at noon: near its midnight a search covers two days."""
    shift = datetime(2026, 10, 19, 17, tzinfo=timezone.utc).timestamp() - time.time()
    monkeypatch.setattr(reolink, "time", SimpleNamespace(time=lambda: time.time() + shift, monotonic=time.monotonic))
    return lambda: datetime.now(timezone.utc) + timedelta(seconds=shift)


def test_credentials():
    c = reolink.load_credentials({"address": " http://192.0.2.7/ ", "username": "admin", "password": fakes.PASSWORD})
    assert (c.host, c.port, c.use_https, c.username, c.password, c.bc_port) == ("192.0.2.7", 80, False, "admin", fakes.PASSWORD, 9000)
    assert fakes.PASSWORD not in repr(c)
    pasted = {"address": f"http://admin:{fakes.PASSWORD}@192.0.2.7:8080/live", "username": "admin", "password": fakes.PASSWORD}
    assert [(c.host, c.port) for c in map(reolink.load_credentials, (pasted, {**pasted, "port": 81}))] == [("192.0.2.7", 8080), ("192.0.2.7", 81)]
    for typed in ("http://admin:p/w@rd@192.0.2.7/", "192.0.2.7 admin p/w", "192.0.2.7?user=admin&password=p/w", "rtsp://admin:pw@192.0.2.7/live"):
        assert reolink.load_credentials({**pasted, "address": typed}).host == "192.0.2.7"
    assert reolink.load_credentials({**fakes.options("nvr", 0), "https": True}).port == 443
    for missing in ("address", "username", "password"):
        with pytest.raises(reolink.NvrAuthError, match="no address or login"):
            reolink.load_credentials({**fakes.options("nvr", 80), missing: ""})

def _run(coro):
    return asyncio.run(coro)


def test_client_logs_in_once_searches_and_relogs_when_the_token_dies(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    search = [fakes.search_entry(NAME, (2026, 10, 19, 10, 0, 1), (2026, 10, 19, 10, 30, 1), (2026, 10, 19, 15, 0, 1))]

    async def main():
        nvr = fakes.FakeNvr(search)
        async with TestServer(nvr.app) as srv:
            opts = fakes.options(srv.host, srv.port)
            client = reolink.NvrClient(lambda: reolink.load_credentials(opts))
            await client.start()
            try:
                assert await client.utc_offset() == -5 * 3600
                rec = await client.find(7, "sub", START_MS + 600_000)
                assert rec and rec.name == NAME and rec.start_ms == START_MS
                assert await client.find(7, "main", START_MS) is None
                assert await client.find(7, "sub", START_MS + 1000) == rec  # that day is held: not searched again
                assert len(nvr.searches) == 2
                nvr.expire_next = True
                assert await client.search(7, "sub", datetime(2026, 10, 19, 9), datetime(2026, 10, 19, 11)) == [rec]
                nvr.answers["GetTime"] = {"Dst": {"enable": 1, "offset": 1}, "Time": {"isDst": 1, "timeZone": 0}}
                client._offset = None
                assert await client.utc_offset() == 3600  # summer time
            finally:
                await client.close()
            assert nvr.logins == 2 and nvr.logouts == 1
            day = nvr.searches[0]  # the whole local day of 10:10
            assert (day["StartTime"]["day"], day["StartTime"]["hour"], day["EndTime"]["day"], day["EndTime"]["hour"]) == (19, 0, 19, 23)

    _run(main())
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("nvr_timeline"))
    assert "Logged in" in ours
    assert fakes.PASSWORD not in ours and "tok" not in ours


def test_wrong_password_is_reported_without_the_password():
    async def main():
        nvr = fakes.FakeNvr()
        async with TestServer(nvr.app) as srv:
            client = reolink.NvrClient(lambda: reolink.Credentials(srv.host, srv.port, False, "admin", "wrong-pw"))
            await client.start()
            try:
                with pytest.raises(reolink.NvrAuthError) as info:
                    await client.utc_offset()
                assert "wrong-pw" not in str(info.value)
                assert "login failed" in client.last_error
            finally:
                await client.close()

    _run(main())


@pytest.mark.parametrize(("host", "closed"), [("127.0.0.1", True), ("nobody.invalid", False)])
def test_a_closed_port_and_nobody_at_all_are_told_apart(host, closed):
    async def main():
        client = reolink.NvrClient(lambda: reolink.Credentials(host, 9, False, "u", "p"), timeout=2)
        await client.start()
        try:
            with pytest.raises(reolink.NvrGoneError) as info:
                await client.utc_offset()
            assert info.value.closed is closed
        finally:
            await client.close()

    _run(main())


def test_too_many_logins_is_not_a_wrong_password():
    async def main():
        nvr = fakes.FakeNvr()
        nvr.full = True
        async with TestServer(nvr.app) as srv:
            client = reolink.NvrClient(lambda: reolink.Credentials(srv.host, srv.port, False, fakes.USERNAME, fakes.PASSWORD))
            await client.start()
            try:
                with pytest.raises(reolink.NvrError) as info:
                    await client.utc_offset()
                assert not isinstance(info.value, reolink.NvrAuthError)
            finally:
                await client.close()

    _run(main())


def _name(utc: datetime, channel: int = 7, stream: str = "sub") -> str:
    return f"{1 if stream == 'sub' else 0}-{channel}-0-01{utc:%y}{utc.month - 1:02d}{utc:%d%H%M%S}-00000"


def _t(d: datetime) -> tuple:
    return (d.year, d.month, d.day, d.hour, d.minute, d.second)


def test_days_are_kept_but_the_recording_in_progress_is_searched_again(tmp_path, monkeypatch, noon):
    monkeypatch.setattr(reolink, "WARM_DELAY_S", 0.01)
    now_utc = noon().replace(microsecond=0, tzinfo=None)
    live_utc = now_utc - timedelta(minutes=10)
    live = fakes.search_entry(_name(live_utc), _t(live_utc - timedelta(hours=5)), _t(now_utc - timedelta(hours=5)), _t(live_utc))
    old = fakes.search_entry(NAME, (2026, 10, 19, 10, 0, 1), (2026, 10, 19, 10, 30, 1), (2026, 10, 19, 15, 0, 1))
    old_main = fakes.search_entry("0" + NAME[1:], (2026, 10, 19, 10, 0, 1), (2026, 10, 19, 10, 30, 1), (2026, 10, 19, 15, 0, 1))

    async def main():
        nvr = fakes.FakeNvr([old, old_main, live])
        async with TestServer(nvr.app) as srv:
            opts = fakes.options(srv.host, srv.port)
            client = reolink.NvrClient(lambda: reolink.load_credentials(opts))
            await client.start()
            try:
                assert (await client.find(7, "sub", START_MS + 5_000)).name == NAME
                await asyncio.sleep(0.2)  # the main stream's day is searched meanwhile
                assert [(s["streamType"], s["StartTime"]["day"]) for s in nvr.searches] == [("sub", 19), ("main", 19)]
                assert (await client.find(7, "main", START_MS + 900_000)).name == "0" + NAME[1:]
                assert len(nvr.searches) == 2
                # Near the end of the part being recorded when it was listed: searched again every time.
                t_live = int((live_utc + timedelta(minutes=9, seconds=30)).replace(tzinfo=timezone.utc).timestamp() * 1000)
                for _ in range(2):
                    assert (await client.find(7, "sub", t_live)).name == _name(live_utc)
                assert sum(1 for s in nvr.searches if s["streamType"] == "sub") == 3
            finally:
                await client.close()

    _run(main())


def test_searches_take_turns(tmp_path, monkeypatch):
    monkeypatch.setattr(reolink, "WARM_DELAY_S", 60)  # the High warm-ups would take the busy answers meant here
    entries = [
        fakes.search_entry(_name(datetime(2026, 10, 19, 15, 0, 1), ch), (2026, 10, 19, 10, 0, 1), (2026, 10, 19, 10, 30, 1), (2026, 10, 19, 15, 0, 1))
        for ch in range(6)
    ]

    async def main():
        nvr = fakes.FakeNvr(entries)
        async with TestServer(nvr.app) as srv:
            opts = fakes.options(srv.host, srv.port)
            client = reolink.NvrClient(lambda: reolink.load_credentials(opts))
            await client.start()
            try:
                got = await asyncio.gather(*(client.find(ch, "sub", START_MS + 1000) for ch in range(6)))
                assert [r.channel for r in got] == list(range(6))
                nvr.busy_searches = 2  # the NVR busy with someone else's: tried again
                assert (await client.find(7, "main", START_MS)) is None
                nvr.busy_searches = 3
                with pytest.raises(reolink.NvrError) as info:
                    await client.find(6, "main", START_MS)
                assert info.value.code == -17
            finally:
                await client.close()

    _run(main())


def test_local_days_near_midnight():
    off = -5 * 3600
    at = lambda *t: int(datetime(*t, tzinfo=timezone.utc).timestamp() * 1000) - off * 1000  # noqa: E731  (local time)
    d = datetime(2026, 10, 19).date()
    assert reolink.local_days(at(2026, 10, 19, 12, 0), off) == [d]
    assert reolink.local_days(at(2026, 10, 19, 0, 5), off) == [d - timedelta(days=1), d]
    assert reolink.local_days(at(2026, 10, 19, 23, 55), off) == [d, d + timedelta(days=1)]


def test_a_moment_well_inside_the_recording_being_written_needs_no_search(tmp_path, noon):
    now_utc = noon().replace(microsecond=0, tzinfo=None)
    live_utc = now_utc - timedelta(minutes=10)
    live = fakes.search_entry(_name(live_utc), _t(live_utc - timedelta(hours=5)), _t(now_utc - timedelta(hours=5)), _t(live_utc))

    async def main():
        nvr = fakes.FakeNvr([live])
        async with TestServer(nvr.app) as srv:
            opts = fakes.options(srv.host, srv.port)
            client = reolink.NvrClient(lambda: reolink.load_credentials(opts))
            await client.start()
            try:
                at = lambda d: int((live_utc + d).replace(tzinfo=timezone.utc).timestamp() * 1000)  # noqa: E731
                assert (await client.find(7, "sub", at(timedelta(minutes=2)))).name == _name(live_utc)
                n = len(nvr.searches)
                for _ in range(3):  # 2 to 8 min into the 10 recorded when it was listed: as listed
                    assert (await client.find(7, "sub", at(timedelta(minutes=8)))).name == _name(live_utc)
                assert len(nvr.searches) == n
                await client.find(7, "sub", at(timedelta(minutes=9, seconds=30)))  # near its listed end: again
                assert len(nvr.searches) == n + 1
            finally:
                await client.close()

    _run(main())


def test_two_who_want_the_same_day_share_one_search(monkeypatch):
    monkeypatch.setattr(reolink, "WARM_DELAY_S", 60)

    async def main():
        nvr = fakes.FakeNvr([fakes.search_entry(NAME, (2026, 10, 19, 10, 0, 1), (2026, 10, 19, 10, 30, 1), (2026, 10, 19, 15, 0, 1))])
        async with TestServer(nvr.app) as srv:
            opts = fakes.options(srv.host, srv.port)
            client = reolink.NvrClient(lambda: reolink.load_credentials(opts))
            await client.start()
            try:
                one, two = await asyncio.gather(*(client.find(7, "sub", START_MS + s * 1000) for s in (60, 90)))
                assert one == two and one.name == NAME and len(nvr.searches) == 1
            finally:
                await client.close()

    _run(main())


def test_a_reply_that_is_no_http_names_no_token():
    async def main():
        async def answer(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 what\r\n\r\n")
            writer.close()

        srv = await asyncio.start_server(answer, "127.0.0.1", 0)
        creds = reolink.Credentials("127.0.0.1", srv.sockets[0].getsockname()[1], False, "u", "p")
        client = reolink.NvrClient(lambda: creds)
        await client.start()
        client._creds, client._token, client._token_until = creds, "s3ss10n", float("inf")
        try:
            with pytest.raises(reolink.NvrError, match="unexpected reply") as info:
                await client.utc_offset()
            assert "s3ss10n" not in str(info.value) and info.value.__suppress_context__
        finally:
            client._token = None
            await client.close()
            srv.close()

    _run(main())
