"""Two-way audio: the viewer's microphone to a camera's speaker, through the NVR.

The page (web/src/core/talk.js) sends the phone's microphone as 16 kHz mono 16-bit PCM, little-endian, over a WebSocket,
`GET /api/talk?channel=N` through ingress (server.py). This module talks to the camera the way the Reolink app does, over the NVR's own protocol (Baichuan), on a connection of its own:

  TalkAbility (10)  channel extension -> the formats the camera takes: IMA ADPCM ("DVI4"), 16000 Hz, 16 bit, mono,
                    1024 samples a block, full duplex, on every camera surveyed;
  TalkConfig (201)  opens the session in that format (status 200);
  Talk (202)        one block per message: an AES-encrypted <Extension> (binaryData 1, channelId), then the media
                    packet, not encrypted: "01wb", the payload length twice (u16), 0x0001, the nibble count (u16),
                    the block (the decoder's starting state in 4 bytes, then two samples a byte, the first in the
                    high nibble);
  talk close (11)   releases the camera.

The XML is written as the cameras write it: the declaration ending " ?>", one element per line, a trailing newline.
A TalkConfig laid out any other way is refused (status 400).

The protocol facts are as worked out by reostream (github.com/VoltTech21/reostream: internal/baichuan/talk.go,
login.go, internal/adpcm; AGPL-3.0), whose survey of cameras is meant by "surveyed". Unlike reostream, a camera behind the
NVR is not refused for "no speaker": that flag (Support audioTalk) describes the NVR itself, and cameras behind it do talk
through it, as in the Reolink app. The NVR's own TalkAbility answer for the channel is the check here: no adpcm format
offered, no session.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import struct
import sys
import xml.etree.ElementTree as ET
from array import array
from dataclasses import dataclass
from typing import AsyncIterator, Callable

from baichuan import BcClient, BcError
from reolink import Credentials

_LOGGER = logging.getLogger("nvr_timeline.talk")

CMD_TALK_ABILITY = 10
CMD_TALK_CLOSE = 11
CMD_TALK_CONFIG = 201
CMD_TALK = 202

RATE = 16000  # what the page sends; also the only rate accepted from a camera
SAMPLES_PER_BLOCK = 1024
BLOCK_BYTES = 4 + SAMPLES_PER_BLOCK // 2
MEDIA_MAGIC = b"01wb"  # an ADPCM audio packet
INNER_MAGIC = b"\x00\x01"
ABILITY_WAIT_S = 5.0
# Each try is a new connection: an NVR that was stuck for a moment often answers the second one. The page waits 13 s.
OPEN_TRIES_S = (2.5, 4.0)  # how long a try waits for each answer
OPEN_MAX_S = 10.0
NOT_ANSWERING = "The camera recorder isn't answering. It may be restarting: try again in a minute."
CLOSE_WAIT_S = 2.0
HANG_UP_S = 2.0  # a new talk waits this long for the last one to hang up

XML_DECL = '<?xml version="1.0" encoding="UTF-8" ?>'

STEPS = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107,
    118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963,
    1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894,
    6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794,
    32767,
)  # fmt: skip
INDEX_STEP = (-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8)


class TalkError(BcError):
    """A talk session could not be opened or carried on (the message is shown to the viewer)."""


class TalkBusy(TalkError):
    """Someone else is talking through this camera."""


# ── XML, as the cameras write it ──
def doc(compact: str) -> str:
    """The declaration, then one element per line (a break wherever one tag ends and the next begins), then a newline."""
    return XML_DECL + "\n" + compact.replace("><", ">\n<") + "\n"


def channel_ext(channel: int) -> str:
    return doc(f'<Extension version="1.1"><channelId>{channel}</channelId></Extension>')


def talk_data_ext(channel: int) -> str:
    return doc(f'<Extension version="1.1"><binaryData>1</binaryData><channelId>{channel}</channelId></Extension>')


@dataclass(frozen=True)
class TalkFormat:
    duplex: str
    stream_mode: str
    audio_type: str
    sample_rate: int
    precision: int
    samples_per_block: int
    sound_track: str


def talk_config_xml(channel: int, f: TalkFormat) -> str:
    return doc(
        f'<body><TalkConfig version="1.1"><channelId>{channel}</channelId><duplex>{f.duplex}</duplex>'
        f"<audioStreamMode>{f.stream_mode}</audioStreamMode><audioConfig><audioType>{f.audio_type}</audioType>"
        f"<sampleRate>{f.sample_rate}</sampleRate><samplePrecision>{f.precision}</samplePrecision>"
        f"<lengthPerEncoder>{f.samples_per_block}</lengthPerEncoder><soundTrack>{f.sound_track}</soundTrack>"
        "</audioConfig></TalkConfig></body>"
    )


def parse_talk_ability(text: str) -> TalkFormat:
    """The camera's preferred format: its first duplex mode, mixAudioStream when offered (as the Reolink app asks)
    else the first stream mode, and the audioConfig with the lowest priority value."""
    try:
        root = ET.fromstring(text.encode("utf8"))
    except ET.ParseError:
        raise TalkError("the camera's talk abilities could not be read") from None
    ability = root.find("TalkAbility") if root.tag != "TalkAbility" else root
    if ability is None:
        raise TalkError("the NVR did not describe this camera's talk")
    configs = ability.findall("./audioConfigList/audioConfig")
    if not configs:
        raise TalkError("this camera offers no talk audio")

    def num(el: ET.Element, tag: str, default: int = 0) -> int:
        try:
            return int((el.findtext(tag) or "").strip())
        except ValueError:
            return default

    best = min(configs, key=lambda c: num(c, "priority", 1 << 30))
    duplexes = [d.text.strip() for d in ability.findall("./duplexList/duplex") if d.text]
    modes = [m.text.strip() for m in ability.findall("./audioStreamModeList/audioStreamMode") if m.text]
    mode = "mixAudioStream" if "mixAudioStream" in modes else (modes[0] if modes else "followVideoStream")
    return TalkFormat(
        duplex=duplexes[0] if duplexes else "FDX",
        stream_mode=mode,
        audio_type=(best.findtext("audioType") or "").strip(),
        sample_rate=num(best, "sampleRate"),
        precision=num(best, "samplePrecision"),
        samples_per_block=num(best, "lengthPerEncoder"),
        sound_track=(best.findtext("soundTrack") or "").strip(),
    )


def check_format(f: TalkFormat) -> None:
    """Only what this module encodes (and what every surveyed camera asks for): no guessing at another format."""
    want = ("adpcm", RATE, 16, SAMPLES_PER_BLOCK, "mono")
    got = (f.audio_type, f.sample_rate, f.precision, f.samples_per_block, f.sound_track)
    if got != want:
        raise TalkError("this camera wants talk audio as %s %d Hz %d-bit, %d a block, %s, which is not supported" % got)


# ── IMA ADPCM ("DVI4") ──
class AdpcmEncoder:
    """Keeps the predictor across blocks, so consecutive blocks don't each restart from silence and click."""

    def __init__(self) -> None:
        self.predictor = 0
        self.index = 0

    def encode_block(self, samples) -> bytes:
        if len(samples) != SAMPLES_PER_BLOCK:
            raise ValueError("a block is %d samples" % SAMPLES_PER_BLOCK)
        out = bytearray(BLOCK_BYTES)
        # The preamble is the state the decoder starts from: as it stands before this block's samples.
        struct.pack_into("<hBB", out, 0, self.predictor, self.index, 0)
        pred, idx = self.predictor, self.index
        for i, s in enumerate(samples):
            step = STEPS[idx]
            delta = s - pred
            code = 0
            if delta < 0:
                code = 8
                delta = -delta
            diff = step >> 3
            if delta >= step:
                code |= 4
                delta -= step
                diff += step
            step >>= 1
            if delta >= step:
                code |= 2
                delta -= step
                diff += step
            step >>= 1
            if delta >= step:
                code |= 1
                diff += step
            pred = pred - diff if code & 8 else pred + diff
            pred = -32768 if pred < -32768 else 32767 if pred > 32767 else pred
            idx += INDEX_STEP[code]
            idx = 0 if idx < 0 else 88 if idx > 88 else idx
            if i & 1:
                out[4 + (i >> 1)] |= code
            else:
                out[4 + (i >> 1)] = code << 4  # the first of each pair in the high nibble, as the app sends it
        self.predictor, self.index = pred, idx
        return bytes(out)


def decode_block(block: bytes) -> list[int]:
    """One DVI4 block back to samples (tests; and what the camera does)."""
    pred, idx = struct.unpack_from("<hB", block, 0)
    idx = min(max(idx, 0), 88)
    out = []
    for byte in block[4:]:
        for code in (byte >> 4, byte & 0x0F):
            step = STEPS[idx]
            diff = step >> 3
            if code & 4:
                diff += step
            if code & 2:
                diff += step >> 1
            if code & 1:
                diff += step >> 2
            pred = pred - diff if code & 8 else pred + diff
            pred = min(max(pred, -32768), 32767)
            idx = min(max(idx + INDEX_STEP[code], 0), 88)
            out.append(pred)
    return out


def talk_packet(block: bytes) -> bytes:
    """The media framing around one block: magic, the payload length twice, 0x0001, the nibble count, the block."""
    payload = 4 + len(block)
    return MEDIA_MAGIC + struct.pack("<HH", payload, payload) + INNER_MAGIC + struct.pack("<H", len(block) - 4) + block


# ── a session ──
class TalkSession:
    """One camera's speaker, on a Baichuan connection of its own: open(), write() PCM as it comes, close()."""

    def __init__(self, credentials: Callable[[], Credentials], channel: int) -> None:
        self.channel = channel
        self._credentials = credentials
        self._client: BcClient | None = None
        self._counter = 0
        self._encoder = AdpcmEncoder()
        self._pcm = bytearray()
        self._open = False
        self.format: TalkFormat | None = None
        self.blocks = 0

    def _seq(self) -> int:
        # The message id's bytes are channel, stream (0), counter, handle (0), as the app and reostream send them.
        self._counter = (self._counter + 1) & 0xFF
        return self._counter << 8

    async def open(self) -> TalkFormat:
        try:
            async with asyncio.timeout(OPEN_MAX_S):
                for patience in OPEN_TRIES_S:
                    try:
                        return await self._open_once(patience)
                    except TalkError:  # the NVR answered: this camera can't talk, asking again won't help
                        raise
                    except BcError as err:
                        _LOGGER.info("Talk to channel %d: %s", self.channel, err)
                        client, self._client = self._client, None
                        if client is not None:
                            await client.close()
        except TimeoutError:
            pass
        raise TalkError(NOT_ANSWERING)

    async def _open_once(self, patience: float) -> TalkFormat:
        c = self._credentials()
        self._client = BcClient(c.host, c.bc_port, c.username, c.password, timeout=patience)
        await self._client.connect()
        await self._client.login()
        fmt = await self._ability()
        check_format(fmt)
        try:
            await self._client.request(
                CMD_TALK_CONFIG, talk_config_xml(self.channel, fmt), ext=channel_ext(self.channel),
                ch_id=self.channel, seq=self._seq(),
            )  # fmt: skip
        except BcError as err:
            raise TalkError(f"the camera refused to talk ({err})") from None
        self.format = fmt
        self._open = True
        _LOGGER.info("Talk to channel %d open (%s %d Hz, %s, %s)", self.channel, fmt.audio_type, fmt.sample_rate, fmt.duplex, fmt.stream_mode)
        return fmt

    async def _ability(self) -> TalkFormat:
        assert self._client is not None
        queue: asyncio.Queue = asyncio.Queue()
        seq = self._seq()
        msg = await self._client.request(CMD_TALK_ABILITY, ext=channel_ext(self.channel), ch_id=self.channel, seq=seq, stream=queue)
        try:
            text = self._client.text(msg)
            loop = asyncio.get_running_loop()
            deadline = loop.time() + ABILITY_WAIT_S
            # The answer can come as an empty message first, then the one with the document.
            while "TalkAbility" not in text:
                try:
                    nxt = await asyncio.wait_for(queue.get(), max(0.01, deadline - loop.time()))
                except asyncio.TimeoutError:
                    raise TalkError("the NVR did not describe this camera's talk") from None
                if nxt is None:
                    raise TalkError("the NVR closed the connection")
                text = self._client.text(nxt)
        finally:
            self._client.release(CMD_TALK_ABILITY, self.channel, seq)
        return parse_talk_ability(text)

    async def write(self, pcm: bytes) -> None:
        """16-bit little-endian mono PCM at 16 kHz; sent a block (64 ms) at a time as it fills."""
        if not self._open or self._client is None:
            raise TalkError("the talk session is closed")
        self._pcm += pcm
        while len(self._pcm) >= 2 * SAMPLES_PER_BLOCK:
            await self._send(bytes(self._pcm[: 2 * SAMPLES_PER_BLOCK]))
            del self._pcm[: 2 * SAMPLES_PER_BLOCK]

    async def _send(self, raw: bytes) -> None:
        assert self._client is not None
        samples = array("h")
        samples.frombytes(raw)
        if sys.byteorder == "big":
            samples.byteswap()
        block = self._encoder.encode_block(samples)
        await self._client.send_media(CMD_TALK, talk_data_ext(self.channel), talk_packet(block), ch_id=self.channel, seq=self._seq())
        self.blocks += 1

    async def close(self) -> None:
        client = self._client
        if client is None:
            return
        try:
            if self._open:
                if self._pcm:  # the last words, padded to a whole block (a short block would be decoded as a full one)
                    tail = bytes(self._pcm[: 2 * SAMPLES_PER_BLOCK])
                    self._pcm.clear()
                    try:
                        await self._send(tail + bytes(2 * SAMPLES_PER_BLOCK - len(tail)))
                    except BcError:
                        pass
                self._open = False
                try:
                    await client.request(CMD_TALK_CLOSE, ext=channel_ext(self.channel), ch_id=self.channel, seq=self._seq(), timeout=CLOSE_WAIT_S)
                except BcError:
                    pass
                _LOGGER.info("Talk to channel %d closed after %d blocks (%.1f s)", self.channel, self.blocks, self.blocks * SAMPLES_PER_BLOCK / RATE)
        finally:
            self._open = False
            self._client = None
            await client.close()


class TalkManager:
    """At most one talker per camera."""

    def __init__(self, credentials: Callable[[], Credentials]) -> None:
        self._credentials = credentials
        self._busy: set[int] = set()

    @contextlib.asynccontextmanager
    async def session(self, channel: int) -> AsyncIterator[TalkSession]:
        # The last talk may be hanging up still (the NVR takes a moment): somebody who muted and speaks again.
        loop = asyncio.get_running_loop()
        until = loop.time() + HANG_UP_S
        while channel in self._busy:
            if loop.time() > until:
                raise TalkBusy("someone else is talking through this camera")
            await asyncio.sleep(0.05)
        self._busy.add(channel)
        session = TalkSession(self._credentials, channel)
        try:
            await session.open()
            yield session
        finally:
            try:
                await session.close()
            finally:
                self._busy.discard(channel)
