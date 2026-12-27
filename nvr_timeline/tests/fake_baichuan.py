"""A fake Reolink NVR speaking the Baichuan subset the add-on uses (for the tests).

nonce + login (Reolink's XOR cipher, md5 hashes), then AES-CFB messages: ReplaySeek (123) positions the next
replay, a FileInfoList start (5) streams a synthetic recording from the GOP at that moment, the stop (7) ends it.
Like the NVR: the start reply has no payload, then a 32-byte replay header arrives, then data packets with
arbitrary bytes in the status/class fields. The first media packet's first 1024 bytes are AES-encrypted
(`<encryptLen>`), and an end marker (status 300) follows the last frame.
"""

from __future__ import annotations

import asyncio
import re
import struct
from datetime import datetime, timezone

import baichuan as B

NONCE = "a1b2c3d4"
SPS = bytes.fromhex("67640033ac1514a0e01064")
PPS = bytes.fromhex("68ee3cb0")
ADTS = bytes.fromhex("fff1604040fffc")  # AAC LC, 16 kHz, mono, 519-byte frames
FPS = 10
GOP_FRAMES = 10
US_BASE = 4_270_000_000  # the recording clock wraps past 2**32 during the file
# A camera's TalkAbility answer, as every surveyed camera gives it (reostream's survey).
TALK_ABILITY = (
    '<?xml version="1.0" encoding="UTF-8" ?>\n<body>\n<TalkAbility version="1.1">\n<duplexList>\n<duplex>FDX</duplex>\n'
    "</duplexList>\n<audioStreamModeList>\n<audioStreamMode>followVideoStream</audioStreamMode>\n</audioStreamModeList>\n"
    "<audioConfigList>\n<audioConfig>\n<priority>0</priority>\n<audioType>adpcm</audioType>\n<sampleRate>16000</sampleRate>\n"
    "<samplePrecision>16</samplePrecision>\n<lengthPerEncoder>1024</lengthPerEncoder>\n<soundTrack>mono</soundTrack>\n"
    "</audioConfig>\n</audioConfigList>\n</TalkAbility>\n</body>\n"
)


def pad8(b: bytes) -> bytes:
    return b + bytes((8 - len(b) % 8) % 8)


def video_frame(key: bool, us: int, posix: int, n: int) -> bytes:
    if key:
        payload = b"\x00\x00\x00\x01" + SPS + b"\x00\x00\x00\x01" + PPS + b"\x00\x00\x00\x01\x65" + bytes([n % 251]) * 300
        extra = struct.pack("<II", posix, 0)
    else:
        payload = b"\x00\x00\x00\x01\x41" + bytes([n % 251]) * 60
        extra = b""
    head = (b"00dc" if key else b"01dc") + b"H264" + struct.pack("<IIII", len(payload), len(extra), us % (1 << 32), 26)
    return pad8(head + extra + payload)


def audio_frame(n: int) -> bytes:
    data = ADTS + bytes([n % 251]) * 512
    return pad8(b"05wb" + struct.pack("<HH", len(data), len(data)) + data)


class Recording:
    """seconds long, starting at start_utc; GOPs of 1 s."""

    def __init__(self, start_utc: datetime, seconds: int) -> None:
        self.start = start_utc
        self.seconds = seconds

    def begins(self, t_s: float) -> int:
        """The second of the first keyframe from there on."""
        return int(t_s)

    def stream_from(self, t_s: float, keyframes_only: bool = False) -> bytes:
        """BcMedia bytes from the GOP at t_s (rounded down) to the end (keyframes only: as at playSpeed 16)."""
        out = bytearray()
        first = int(t_s)
        for f in range(first * FPS, self.seconds * FPS):
            key = f % GOP_FRAMES == 0
            if keyframes_only and not key:
                continue
            us = US_BASE + f * 100_000
            out += video_frame(key, us, int(self.start.timestamp()) + f // FPS, f)
            if f % 5 == 0:
                out += audio_frame(f)
                out += audio_frame(f + 1)
        return bytes(out)


async def _nothing(_name: str) -> None:
    pass


class FakeBaichuan:
    def __init__(self, recordings: dict[str, Recording], username: str = "admin", password: str = "pw", utc_offset: int = -5 * 3600, chunk: int = 4096) -> None:
        self.recordings = recordings
        self.username = username
        self.password = password
        self.offset = utc_offset
        self.chunk = chunk
        self.key = B.md5_modern(f"{NONCE}-{password}")[:16].encode()
        self.logins = 0
        self.open = 0  # connections
        self.logout_s = 0.0
        self.seeks: list[datetime] = []
        self.starts: list[str] = []
        self.stops = 0
        self.refuse_login = False
        self.deaf = 0  # this many next connections get no answer at all (a stuck NVR)
        self.drop_after_chunks: int | None = None  # cut the connection mid-replay once, after that many chunks
        self.pace = 0.0  # seconds between chunks (the NVR isn't instant: exposes races)
        self.ignore_seek_once = False  # the next replay starts at the file's start (seen at the live edge)
        self.speeds: list[int] = []
        self.thins_at = 16  # from this playSpeed on only keyframes come
        # At playSpeed 1 the NVR sends some GOPs at once, then one GOP at a time as it plays (cut.py jumps on instead).
        self.burst: int | None = None
        self.tick = 0.0
        self.torn = 0  # the burst stops this many bytes before that GOP's end
        self.paces_holes = False  # a hole in the recording takes its time too (a `tick` for each GOP that isn't there)
        self.off_by: list[int] = []  # the next replays begin this many keyframes after the one asked for
        self._rests: dict[str, list[int]] = {}  # recording -> bytes from each of its GOPs on
        self.no_end_marker = False  # a finished recording just goes quiet at its end (seen at speed 32)
        # Two-way audio (talk.py): what the client sent, per channel byte of the message id.
        self.talk_ability_xml = TALK_ABILITY
        self.ability_requests: list[int] = []
        self.talk_configs: list[tuple[int, str, str]] = []  # (channel byte, extension, TalkConfig)
        self.talk_packets: list[tuple[int, str, bytes]] = []  # (channel byte, extension, media packet)
        self.talk_closes: list[int] = []
        self.refuse_talk = False
        # What the cameras saw (events.py): channel -> [(start, end: datetime, local; alarmType; fileName; fileId)]
        self.saw: dict[int, list[tuple]] = {}
        self.finds: list[tuple[int, datetime, datetime]] = []  # what was asked for: channel, from, to (local)
        self.found: dict[int, list[tuple]] = {}  # open searches: handle -> what is left
        self.knows_find = True
        self.listening: dict[asyncio.StreamWriter, int] = {}  # who asked to be told what the cameras see (sees.py)
        self.now: dict[int, str] = {}
        self.ports: dict[str, tuple[int, bool]] | None = None  # "rtsp": (554, is it on?); None: it doesn't tell
        self.may_ports = True  # this user may switch them on
        self.on_port = _nothing  # one was switched on
        self.server: asyncio.base_events.Server | None = None

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def tell(self, now: dict[int, str]) -> None:
        """What each camera sees now: {channel: "people,vehicle"}. As the NVR says it, for all of them, whenever something changes."""
        events = "".join(f"<AlarmEvent version=\"1.1\">\n<channelId>{c}</channelId>\n<status>{'MD' if w else 'none'}</status>\n<AItype>{w or 'none'}</AItype>\n<timeStamp>0</timeStamp>\n</AlarmEvent>\n" for c, w in now.items())
        xml = f'<?xml version="1.0" encoding="UTF-8" ?>\n<body>\n<AlarmEventList version="1.1">\n{events}</AlarmEventList>\n</body>\n'
        for writer, mess_id in self.listening.items():
            self._reply(writer, B.EVENT, mess_id, 200, B.aes(self.key, xml.encode(), True))
            await writer.drain()

    async def close(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        seek: dict[int, datetime] = {}
        streaming: dict[int, asyncio.Task] = {}
        self.open += 1
        try:
            if self.deaf:
                self.deaf -= 1
                while await reader.read(4096):
                    pass
                return
            while True:
                head = await reader.readexactly(20)
                cmd, length, mess_id = struct.unpack_from("<III", head, 4)
                cls = head[18:20]
                offset = int.from_bytes(await reader.readexactly(4), "little") if cls == B.CLS_MODERN else 0
                body = await reader.readexactly(length) if length else b""
                ch = mess_id & 0xFF
                if cmd == B.CMD_LOGIN and cls == B.CLS_LEGACY:
                    xml = f'<?xml version="1.0" encoding="UTF-8" ?>\n<body>\n<Encryption version="1.1">\n<type>md5</type>\n<nonce>{NONCE}</nonce>\n</Encryption>\n</body>\n'
                    enc = B.bc_crypt(xml.encode(), ch)
                    writer.write(B.MAGIC + struct.pack("<III", 1, len(enc), mess_id) + bytes.fromhex("01dd") + B.CLS_20 + enc)
                elif cmd == B.CMD_LOGIN:
                    text = B.bc_crypt(body, ch).decode()
                    ok = (
                        not self.refuse_login
                        and f"<userName>{B.md5_modern(self.username + NONCE)}</userName>" in text
                        and f"<password>{B.md5_modern(self.password + NONCE)}</password>" in text
                    )
                    self.logins += ok
                    self._reply(writer, cmd, mess_id, 200 if ok else 401)
                elif cmd == B.CMD_SEEK:
                    text = B.aes(self.key, body[offset:], False).decode()
                    vals = [int(re.search(f"<{k}>(\\d+)</{k}>", text).group(1)) for k in ("year", "month", "day", "hour", "minute", "second")]
                    when = datetime(*vals)
                    seek[ch] = when
                    self.seeks.append(when)
                    self._reply(writer, cmd, mess_id, 200)
                elif cmd == B.CMD_REPLAY:
                    text = B.aes(self.key, body[offset:], False).decode()
                    file_id = re.search(r"<Id>([^<]+)</Id>", text).group(1)
                    rec = self.recordings.get(file_id)
                    if rec is None:
                        self._reply(writer, cmd, mess_id, 400)
                        continue
                    self.starts.append(file_id)
                    ext = B.aes(self.key, b'<?xml version="1.0" encoding="UTF-8" ?>\n<Extension version="1.1">\n<binaryData>1</binaryData>\n</Extension>\n', True)
                    self._reply(writer, cmd, mess_id, 200, ext)
                    speed_m = re.search(r"<playSpeed>(\d+)</playSpeed>", text)
                    speed = int(speed_m.group(1)) if speed_m else 1
                    self.speeds.append(speed)
                    local = seek.pop(ch, None)
                    if self.ignore_seek_once:
                        self.ignore_seek_once = False
                        local = None
                    t_s = 0.0
                    if local is not None:
                        utc = (local.replace(tzinfo=timezone.utc).timestamp() - self.offset)
                        t_s = max(0.0, utc - rec.start.timestamp())
                    if self.off_by:
                        t_s = max(0.0, int(t_s) + self.off_by.pop(0))
                    t_s = rec.begins(t_s)
                    parts = [rec.stream_from(t_s, speed >= self.thins_at)]
                    if self.burst and speed == 1:
                        if file_id not in self._rests:
                            self._rests[file_id] = [len(rec.stream_from(k)) for k in range(rec.seconds)]
                        rest = self._rests[file_id][int(t_s) + self.burst :]
                        ends = [0] + [len(parts[0]) - r - (self.torn if n == 0 else 0) for n, r in enumerate(rest)] + [len(parts[0])]
                        parts = [parts[0][a:b] for a, b in zip(ends, ends[1:])]
                    streaming[ch] = asyncio.create_task(self._stream(writer, mess_id, parts))
                elif cmd == B.CMD_REPLAY_STOP:
                    task = streaming.pop(ch, None)
                    if task:
                        task.cancel()
                    self.stops += 1
                    self._reply(writer, cmd, mess_id, 200)
                elif cmd in (272, 273, 274):  # what the cameras saw: a search is opened, read page by page, closed
                    text = B.aes(self.key, body[offset:], False).decode()
                    self._reply(writer, cmd, mess_id, 200 if self.knows_find else 400, B.aes(self.key, self._find(cmd, ch - 1, text).encode(), True))
                elif cmd == 10:  # talk ability: an empty answer first, then the document, as the cameras do
                    self.ability_requests.append(ch)
                    self._reply(writer, cmd, mess_id, 200)
                    self._reply(writer, cmd, mess_id, 200, B.aes(self.key, self.talk_ability_xml.encode(), True))
                elif cmd == 201:  # talk config
                    ext = B.aes(self.key, body[:offset], False).decode()
                    self.talk_configs.append((ch, ext, B.aes(self.key, body[offset:], False).decode()))
                    self._reply(writer, cmd, mess_id, 400 if self.refuse_talk else 200)
                elif cmd == 202:  # talk audio: the extension is encrypted, the packet is not; no answer
                    self.talk_packets.append((ch, B.aes(self.key, body[:offset], False).decode(), body[offset:]))
                elif cmd == 11:  # talk close
                    self.talk_closes.append(ch)
                    self._reply(writer, cmd, mess_id, 200)
                elif cmd == 37 and self.ports is not None:  # its ports
                    rows = "".join(f'<{n.capitalize()}Port version="1.1">\n<{n}Port>{p}</{n}Port>\n<enable>{int(on)}</enable>\n</{n.capitalize()}Port>\n' for n, (p, on) in self.ports.items())
                    self._reply(writer, cmd, mess_id, 200, B.aes(self.key, f'<?xml version="1.0" encoding="UTF-8" ?>\n<body>\n{rows}</body>'.encode(), True))
                elif cmd == 36:  # one of them on
                    name = re.search(r"<(\w+)Port version.*<enable>1<", B.aes(self.key, body[offset:], False).decode(), re.S)[1].lower()
                    self._reply(writer, cmd, mess_id, 200 if self.may_ports else 400)
                    if self.may_ports:
                        self.ports[name] = (self.ports[name][0], True)
                        await self.on_port(name)
                elif cmd in (36, 37):
                    self._reply(writer, cmd, mess_id, 400)
                elif cmd == B.CMD_EVENTS:
                    self._reply(writer, cmd, mess_id, 200)
                    self.listening[writer] = mess_id
                    if self.now:
                        await self.tell(self.now)  # what there is already, at once
                else:
                    if cmd == B.CMD_LOGOUT:
                        await asyncio.sleep(self.logout_s)
                    self._reply(writer, cmd, mess_id, 200)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.listening.pop(writer, None)
            for task in streaming.values():
                task.cancel()
            writer.close()
            self.open -= 1

    def _find(self, cmd: int, channel: int, text: str) -> str:
        parts = ("year", "month", "day", "hour", "minute", "second")
        if cmd == 272:
            nums = [int(n) for n in re.findall(r"<(?:year|month|day|hour|minute|second)>(\d+)<", text)]
            a, b = datetime(*nums[:6]), datetime(*nums[6:])
            self.finds.append((channel, a, b))
            handle = len(self.finds)
            self.found[handle] = [e for e in self.saw.get(channel, []) if e[1] >= a and e[0] <= b]
            return f'<?xml version="1.0" encoding="UTF-8" ?>\n<body>\n<findAlarmVideo version="1.1">\n<fileHandle>{handle}</fileHandle>\n</findAlarmVideo>\n</body>'
        handle = int(re.search(r"<fileHandle>(\d+)<", text).group(1))
        if cmd == 274:
            del self.found[handle]
            return ""
        page, self.found[handle] = self.found[handle][:2], self.found[handle][2:]
        time = lambda tag, t: f"<{tag}>" + "".join(f"<{p}>{getattr(t, p)}</{p}>" for p in parts) + f"</{tag}>"  # noqa: E731
        rows = "".join(f"<alarmVideo><fileName>{n}</fileName><alarmType>{w}</alarmType><fileId>{i}</fileId>{time('startTime', s)}{time('endTime', e)}</alarmVideo>" for s, e, w, n, i in page)
        return f'<?xml version="1.0" encoding="UTF-8" ?>\n<body>\n<alarmVideoInfo version="1.1"><bFinished>{int(not self.found[handle])}</bFinished><alarmVideoList>{rows}</alarmVideoList></alarmVideoInfo>\n</body>'

    def _reply(self, writer, cmd: int, mess_id: int, status: int, ext: bytes = b"") -> None:
        writer.write(B.MAGIC + struct.pack("<III", cmd, len(ext), mess_id) + struct.pack("<H", status) + b"\x00\x00" + struct.pack("<I", len(ext)) + ext)

    async def _stream(self, writer, mess_id: int, parts: list[bytes]) -> None:
        plain_ext = b'<?xml version="1.0" encoding="UTF-8" ?>\n<Extension version="1.1">\n<binaryData>1</binaryData>\n</Extension>\n'
        try:
            self._data(writer, mess_id, B.aes(self.key, plain_ext, True), bytes(32))
            first = True
            least = 1 if self.paces_holes else 0
            chunks = [(part[i : i + self.chunk], i == 0 and k > 0) for k, part in enumerate(parts) for i in range(0, max(least, len(part)), self.chunk)]
            for n, (piece, waits) in enumerate(chunks):
                if self.drop_after_chunks is not None and n >= self.drop_after_chunks:
                    self.drop_after_chunks = None
                    writer.transport.abort()
                    return
                if waits:
                    await asyncio.sleep(self.tick)
                if not piece:
                    continue
                if first and len(piece) >= 1024:
                    xml = plain_ext.replace(b"</binaryData>", b"</binaryData>\n<encryptLen>1024</encryptLen>")
                    self._data(writer, mess_id, B.aes(self.key, xml, True), B.aes(self.key, piece[:1024], True) + piece[1024:])
                    first = False
                else:
                    self._data(writer, mess_id, B.aes(self.key, plain_ext, True), piece)
                await writer.drain()
                await asyncio.sleep(self.pace)
            if self.no_end_marker:
                return
            writer.write(B.MAGIC + struct.pack("<III", 5, 0, mess_id) + struct.pack("<H", 300) + b"\x00\x00" + struct.pack("<I", 0))
            await writer.drain()
        except (asyncio.CancelledError, ConnectionError):
            pass

    def _data(self, writer, mess_id: int, ext: bytes, payload: bytes) -> None:
        # Data packets: arbitrary bytes where replies have status and class (the NVR's are random).
        writer.write(B.MAGIC + struct.pack("<III", 5, len(ext) + len(payload), mess_id) + b"\x9d\xfb\x6a\xd6" + struct.pack("<I", len(ext)) + ext + payload)
