"""Tests for the Baichuan client against a fake NVR."""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timezone

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
sys.path.insert(0, HERE)

import baichuan as B  # noqa: E402
import fake_baichuan as fb  # noqa: E402
from bcmedia import BcMediaParser, VideoFrame  # noqa: E402

START = datetime(2026, 10, 19, 15, 0, 1, tzinfo=timezone.utc)  # 10:00:01 at the NVR (UTC-5)


def test_ciphers_and_hashes():
    for off in (0, 7, 250):
        assert B.bc_crypt(B.bc_crypt(b"<?xml hello", off), off) == b"<?xml hello"
    assert B.bc_crypt(b"\x00", 250) != b"\x00"
    key = B.md5_modern("nonce-pw")[:16].encode()
    assert len(B.md5_modern("x")) == 31 and B.md5_modern("x").isupper()
    assert B.aes(key, B.aes(key, b"secret data", True), False) == b"secret data"


async def _with_fake(fn, **kw):
    fake = fb.FakeBaichuan({"1-7-0-01260919150001-00000": fb.Recording(START, 300)}, **kw)
    port = await fake.start()
    try:
        return await fn(fake, port)
    finally:
        await fake.close()


def test_login_replay_from_a_moment_and_stop():
    async def body(fake, port):
        c = B.BcClient("127.0.0.1", port, "admin", "pw")
        await c.connect()
        await c.login()
        r = await c.replay(7, "1-7-0-01260919150001-00000", "sub", datetime(2026, 10, 19, 10, 2, 0))
        parser = BcMediaParser()
        frames = []
        while len([f for f in frames if isinstance(f, VideoFrame)]) < 25:
            chunk = await r.read(5)
            assert chunk is not None
            frames += parser.feed(chunk)
        r.detach()
        await c.stop_replay(7, "0820261019100001", "sub")
        await c.close()
        key = next(f for f in frames if isinstance(f, VideoFrame))
        assert key.key and key.posix == int(START.timestamp()) + 119  # 10:02:00 local
        assert parser.skipped == 0  # the 32-byte replay header was not taken for media
        assert fake.seeks == [datetime(2026, 10, 19, 10, 2, 0)] and fake.stops == 1 and fake.logins == 1

    asyncio.run(_with_fake(body))


def test_the_whole_recording_ends_with_the_end_marker():
    async def body(fake, port):
        c = B.BcClient("127.0.0.1", port, "admin", "pw")
        await c.connect()
        await c.login()
        r = await c.replay(7, "1-7-0-01260919150001-00000", "sub", datetime(2026, 10, 19, 10, 4, 50))
        n = 0
        while (chunk := await r.read(5)) is not None:
            n += len(chunk)
        assert r.ended and n > 0
        await c.close()

    asyncio.run(_with_fake(body))


def test_refusals():
    async def wrong_pw(fake, port):
        c = B.BcClient("127.0.0.1", port, "admin", "nope")
        await c.connect()
        with pytest.raises(B.BcAuthError):
            await c.login()
        await c.close()

    async def unknown_file(fake, port):
        c = B.BcClient("127.0.0.1", port, "admin", "pw")
        await c.connect()
        await c.login()
        with pytest.raises(B.BcError):
            await c.replay(7, "1-7-0-01260919160001-00000", "sub", None)
        await c.close()

    asyncio.run(_with_fake(wrong_pw))
    asyncio.run(_with_fake(unknown_file))

    async def closed():
        c = B.BcClient("127.0.0.1", 9, "a", "b", timeout=1)
        with pytest.raises(B.BcError):
            await c.connect()

    asyncio.run(closed())
