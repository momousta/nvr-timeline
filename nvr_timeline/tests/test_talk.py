"""Two-way audio (talk.py): the documents, the ADPCM encoder, the framing, and a whole session against a fake NVR."""

from __future__ import annotations

import asyncio
import math
import os
import struct
import sys

import pytest
from aiohttp.test_utils import TestClient, TestServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app"))
sys.path.insert(0, HERE)

import fake_baichuan as fb  # noqa: E402
import talk as T  # noqa: E402
from discover import Camera  # noqa: E402
from reolink import Credentials  # noqa: E402
from server import Server  # noqa: E402

FMT = T.TalkFormat("FDX", "followVideoStream", "adpcm", 16000, 16, 1024, "mono")


def test_documents_are_laid_out_as_the_cameras_write_them():
    ext = T.channel_ext(0)
    assert ext == '<?xml version="1.0" encoding="UTF-8" ?>\n<Extension version="1.1">\n<channelId>0</channelId>\n</Extension>\n'
    assert len(ext) == 104  # the size a capture of the Reolink app records for this extension
    assert T.talk_data_ext(4) == (
        '<?xml version="1.0" encoding="UTF-8" ?>\n<Extension version="1.1">\n<binaryData>1</binaryData>\n'
        "<channelId>4</channelId>\n</Extension>\n"
    )
    assert T.talk_config_xml(4, FMT) == (
        '<?xml version="1.0" encoding="UTF-8" ?>\n<body>\n<TalkConfig version="1.1">\n<channelId>4</channelId>\n'
        "<duplex>FDX</duplex>\n<audioStreamMode>followVideoStream</audioStreamMode>\n<audioConfig>\n"
        "<audioType>adpcm</audioType>\n<sampleRate>16000</sampleRate>\n<samplePrecision>16</samplePrecision>\n"
        "<lengthPerEncoder>1024</lengthPerEncoder>\n<soundTrack>mono</soundTrack>\n</audioConfig>\n</TalkConfig>\n</body>\n"
    )


def test_the_camera_s_preferred_format_is_read_from_its_abilities():
    assert T.parse_talk_ability(fb.TALK_ABILITY) == FMT
    two = fb.TALK_ABILITY.replace(
        "<audioConfigList>\n",
        "<audioConfigList>\n<audioConfig>\n<priority>5</priority>\n<audioType>aac</audioType>\n</audioConfig>\n",
    ).replace("<audioStreamMode>followVideoStream</audioStreamMode>", "<audioStreamMode>followVideoStream</audioStreamMode>\n<audioStreamMode>mixAudioStream</audioStreamMode>")
    f = T.parse_talk_ability(two)
    assert f.audio_type == "adpcm" and f.stream_mode == "mixAudioStream"  # lowest priority; the app's stream mode
    with pytest.raises(T.TalkError):
        T.parse_talk_ability('<?xml version="1.0" ?><body><TalkAbility><audioConfigList/></TalkAbility></body>')
    with pytest.raises(T.TalkError, match="not supported"):
        T.check_format(T.TalkFormat("FDX", "followVideoStream", "adpcm", 8000, 16, 1024, "mono"))
    T.check_format(FMT)


def _tone(n: int, start: int = 0, freq: float = 440.0, amp: float = 12000.0) -> list[int]:
    return [int(amp * math.sin(2 * math.pi * freq * (start + i) / 16000)) for i in range(n)]


def test_adpcm_blocks_decode_back_to_the_voice_and_carry_their_state():
    enc = T.AdpcmEncoder()
    pcm = _tone(4 * 1024)
    blocks = [enc.encode_block(pcm[i : i + 1024]) for i in range(0, len(pcm), 1024)]
    assert all(len(b) == T.BLOCK_BYTES == 516 for b in blocks)
    out = [s for b in blocks for s in T.decode_block(b)]
    noise = sum((a - b) ** 2 for a, b in zip(pcm, out))
    signal = sum(a * a for a in pcm)
    assert 10 * math.log10(signal / noise) > 20  # clearly the same sound
    # Each block starts from the state the previous one ended in (no click at the boundary).
    for prev, nxt in zip(blocks, blocks[1:]):
        pred, idx = struct.unpack_from("<hB", nxt)
        assert T.decode_block(prev)[-1] == pred and nxt[3] == 0 and 0 <= idx <= 88
    # Silence encodes to nothing at all; the first sample of a pair is in the high nibble.
    assert T.AdpcmEncoder().encode_block([0] * 1024) == bytes(516)
    up = T.AdpcmEncoder().encode_block([2000] + [0] * 1023)
    assert up[4] >> 4 == 7 and up[4] & 0x0F != 7


def test_a_block_is_framed_as_the_app_frames_its_audio():
    block = bytes(range(256)) * 2 + b"\x01\x02\x03\x04"
    pkt = T.talk_packet(block)
    assert pkt[:4] == b"01wb"
    assert struct.unpack_from("<HH", pkt, 4) == (520, 520)
    assert pkt[8:10] == b"\x00\x01" and struct.unpack_from("<H", pkt, 10)[0] == 512
    assert pkt[12:] == block and len(pkt) % 8 == 0


async def _rig(tmp_path, fn):
    fake = fb.FakeBaichuan({})
    port = await fake.start()
    creds = lambda: Credentials("127.0.0.1", 80, False, fake.username, fake.password, port)  # noqa: E731
    manager = T.TalkManager(creds)
    try:
        return await fn(fake, manager)
    finally:
        await fake.close()


def test_a_session_opens_talks_and_closes_like_the_app(tmp_path):
    async def body(fake, manager):
        pcm = _tone(2 * 1024 + 300)
        raw = struct.pack(f"<{len(pcm)}h", *pcm)
        async with manager.session(4) as s:
            for i in range(0, len(raw), 640):  # 20 ms pieces, as a browser sends them
                await s.write(raw[i : i + 640])
            assert s.blocks == 2  # whole blocks go out as they fill
        await asyncio.sleep(0.05)
        assert fake.ability_requests == [4]
        (ch, ext, cfg), = fake.talk_configs
        assert ch == 4 and ext == T.channel_ext(4) and cfg == T.talk_config_xml(4, FMT)
        assert len(fake.talk_packets) == 3  # the last 300 samples, padded to a block
        assert {(c, e) for c, e, _ in fake.talk_packets} == {(4, T.talk_data_ext(4))}
        heard = [s for _, _, p in fake.talk_packets for s in T.decode_block(p[12:])]
        noise = sum((a - b) ** 2 for a, b in zip(pcm, heard))
        assert 10 * math.log10(sum(a * a for a in pcm) / noise) > 20
        assert heard[len(pcm) :] and max(abs(x) for x in heard[len(pcm) + 64 :]) < 200  # the padding is silence
        assert fake.talk_closes == [4] and fake.logins == 1

    asyncio.run(_rig(tmp_path, body))


def test_a_new_talk_waits_for_the_last_one_to_hang_up(tmp_path):
    async def body(fake, manager):
        started = asyncio.Event()

        async def first():
            async with manager.session(4):
                started.set()
                await asyncio.sleep(0.2)

        task = asyncio.create_task(first())
        await started.wait()
        async with manager.session(4) as s:  # muted, and speaks again
            assert s.format == FMT and task.done()

    asyncio.run(_rig(tmp_path, body))


def test_a_refused_session_and_a_busy_camera(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "HANG_UP_S", 0.2)

    async def body(fake, manager):
        fake.refuse_talk = True
        with pytest.raises(T.TalkError, match="refused"):
            async with manager.session(2):
                pass
        fake.refuse_talk = False
        async with manager.session(2):
            with pytest.raises(T.TalkBusy):
                async with manager.session(2):
                    pass
        async with manager.session(2):  # free again
            pass
        fake.talk_ability_xml = fb.TALK_ABILITY.replace("16000", "8000")
        with pytest.raises(T.TalkError, match="not supported"):
            async with manager.session(3):
                pass
        assert [c for c, _, _ in fake.talk_configs] == [2, 2, 2]  # nothing was opened on 3

    asyncio.run(_rig(tmp_path, body))


def test_a_stuck_nvr_is_asked_again_and_then_explained(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "OPEN_TRIES_S", (0.2, 0.2))

    async def body(fake, manager):
        fake.deaf = 1
        async with manager.session(4) as s:  # the second connection is answered
            assert s.format == FMT
        fake.deaf = 9
        with pytest.raises(T.TalkError, match="may be restarting"):
            async with manager.session(4):
                pass
        fake.deaf = 0
        async with manager.session(4):  # and the camera is not left "busy"
            pass

    asyncio.run(_rig(tmp_path, body))


def test_the_websocket_talks_through_ingress(tmp_path):
    async def body(fake, manager):
        server = Server("test", "", None, None, None, manager, None, None, None, None, None, None, None, None)
        server.cameras = [Camera("ch1", 1, "Gate", True, (640, 360), (2560, 1440), "", "", talk=True)]
        client = TestClient(TestServer(server.app()))
        await client.start_server()
        try:
            assert (await client.get("/api/talk?channel=2")).status == 404
            ws = await client.ws_connect("/api/talk?channel=1")
            assert (await ws.receive_json(timeout=5)) == {"state": "talking", "rate": 16000}
            busy = await client.ws_connect("/api/talk?channel=1")
            assert (await busy.receive_json(timeout=5))["state"] == "error"
            await busy.close()
            pcm = struct.pack("<2048h", *_tone(2048))
            await ws.send_bytes(pcm[:1500])
            await ws.send_bytes(pcm[1500:])
            await ws.send_str("stop")
            await ws.receive(timeout=5)  # the server closes
            await ws.close()
            for _ in range(100):
                if fake.talk_closes:
                    break
                await asyncio.sleep(0.02)
            assert len(fake.talk_packets) == 2 and fake.talk_closes == [1]
        finally:
            await client.close()

    asyncio.run(_rig(tmp_path, body))
