"""A small client for Reolink's own protocol ("Baichuan", TCP 9000): login, and playback of NVR recordings from
any moment.

This is how the Reolink app plays recordings: it positions the replay with `<ReplaySeek>` (cmd 123), then starts
it with a `<FileInfoList>` naming the recording (cmd 5). The NVR then streams the camera's frames (BcMedia) from
the keyframe at that moment. It doesn't download the file from its start, which is all the NVR's HTTP API offers.

Protocol details follow reolink_aio (MIT, the library Home Assistant's Reolink integration uses: framing, the
login and its ciphers) and nodelink-js (MIT, captures of the official app: the seek/start/stop messages).
The password and the session keys never appear in a log line or an error message.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import struct
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms

try:  # cryptography >= 43 keeps CFB among the "decrepit" modes
    from cryptography.hazmat.decrepit.ciphers.modes import CFB
except ImportError:  # pragma: no cover - older cryptography
    from cryptography.hazmat.primitives.ciphers.modes import CFB

_LOGGER = logging.getLogger("nvr_timeline.baichuan")

MAGIC = bytes.fromhex("f0debc0a")
XML_KEY = (0x1F, 0x2D, 0x3C, 0x4B, 0x5A, 0x69, 0x78, 0xFF)
AES_IV = b"0123456789abcdef"
HOST_CH = 250
EVENT_CH = 251
CLS_LEGACY = b"\x14\x65"  # 20-byte header, used for the nonce request
CLS_MODERN = b"\x14\x64"  # 24-byte header with a payload offset
CLS_20 = b"\x14\x66"  # 20-byte modern header (no payload offset)
REPLAY_HEADER_SIZE = 32  # the first binary of a replay describes it; it isn't media
CMD_LOGIN = 1
CMD_LOGOUT = 2
CMD_REPLAY = 5
CMD_REPLAY_STOP = 7
CMD_EVENTS = 31  # from then on it tells what its cameras see, as messages of its own (EVENT)
EVENT = 33
CMD_LINK = 93
CMD_SEEK = 123
END_STATUSES = (300, 331)

LOGIN_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<body>
<LoginUser version="1.1">
<userName>{user}</userName>
<password>{password}</password>
<userVer>1</userVer>
</LoginUser>
<LoginNet version="1.1">
<type>LAN</type>
<udpPort>0</udpPort>
</LoginNet>
</body>
"""
LOGOUT_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<body>
<LoginUser version="1.1">
<userName>{user}</userName>
<password>{password}</password>
<userVer>1</userVer>
</LoginUser>
</body>
"""
CHANNEL_EXT = """<?xml version="1.0" encoding="UTF-8" ?>
<Extension version="1.1">
<channelId>{channel}</channelId>
</Extension>
"""
SEEK_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<body>
<ReplaySeek version="1.1">
<channelId>{channel}</channelId>
<seq>{seq}</seq>
<seekTime>
<year>{t.year}</year>
<month>{t.month}</month>
<day>{t.day}</day>
<hour>{t.hour}</hour>
<minute>{t.minute}</minute>
<second>{t.second}</second>
</seekTime>
</ReplaySeek>
</body>
"""
START_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<body>
<FileInfoList version="1.1">
<FileInfo>
<channelId>{channel}</channelId>
<Id>{file_id}</Id>
<supportSub>{sub}</supportSub>
<playSpeed>{speed}</playSpeed>
<streamType>{stream_type}</streamType>
</FileInfo>
</FileInfoList>
</body>"""
STOP_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<body>
<FileInfoList version="1.1">
<FileInfo>
<channelId>{channel}</channelId>
<name>{name}</name>
<streamType>{stream_type}</streamType>
</FileInfo>
</FileInfoList>
</body>"""


class BcError(Exception):
    """The NVR refused or broke the connection (message safe to log)."""


class BcAuthError(BcError):
    """The login was refused."""


def bc_crypt(buf: bytes, offset: int) -> bytes:
    """Reolink's XOR cipher (encrypts and decrypts), used for the login."""
    offset %= 256
    return bytes(b ^ XML_KEY[(offset + i) % 8] ^ offset for i, b in enumerate(buf))


def md5_modern(text: str) -> str:
    return hashlib.md5(text.encode("utf8")).hexdigest()[:31].upper()


def aes(key: bytes, data: bytes, encrypt: bool) -> bytes:
    if not data:
        return b""
    cipher = Cipher(algorithms.AES(key), CFB(AES_IV))
    op = cipher.encryptor() if encrypt else cipher.decryptor()
    return op.update(data) + op.finalize()


def stream_type_of(stream: str) -> str:
    return "subStream" if stream == "sub" else "mainStream"


@dataclass
class Msg:
    cmd: int
    ch: int
    seq: int
    status: int
    enc: bytes
    ext: bytes
    payload: bytes


async def read_msg(reader: asyncio.StreamReader) -> Msg:
    head = await reader.readexactly(20)
    if head[:4] != MAGIC:
        raise BcError("lost the message framing")
    cmd, length, mess_id = struct.unpack_from("<III", head, 4)
    cls = head[18:20]
    offset = 0
    status = 200
    if cls not in (CLS_LEGACY, CLS_20):
        # 24-byte header. Replies (classes 1464 / 0000) carry a status; replay data packets carry other bytes
        # in those fields, so they get status 0.
        offset = int.from_bytes(await reader.readexactly(4), "little")
        status = int.from_bytes(head[16:18], "little") if cls in (CLS_MODERN, b"\x00\x00") else 0
    body = await reader.readexactly(length) if length else b""
    if offset <= 0 or offset > length:
        offset = length
    return Msg(cmd, mess_id & 0xFF, mess_id >> 8, status, head[16:18], body[:offset], body[offset:])


class BcClient:
    """One TCP connection to the NVR. Requests are matched to replies by (cmd, channel byte, sequence)."""

    def __init__(self, host: str, port: int, username: str, password: str, timeout: float = 10.0) -> None:
        self.host = host
        self.port = port
        self._username = username
        self._password = password
        self._timeout = timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._task: asyncio.Task | None = None
        self._seq = 0
        self._pending: dict[tuple[int, int, int], asyncio.Future] = {}
        self._streams: dict[tuple[int, int, int], asyncio.Queue] = {}
        self._key: bytes | None = None
        self._hashes: tuple[str, str] | None = None
        self.closed = asyncio.Event()
        self.on_event: Callable[[str], None] | None = None  # the recorder's own messages after CMD_EVENTS: what its cameras see now

    # ── connection ──
    async def connect(self) -> None:
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), self._timeout
            )
        except (OSError, asyncio.TimeoutError) as err:
            raise BcError(f"NVR port {self.port} unreachable ({type(err).__name__})") from None
        self._task = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        assert self._reader is not None
        err: BaseException | None = None
        try:
            while True:
                msg = await read_msg(self._reader)
                key = (msg.cmd, msg.ch, msg.seq)
                fut = self._pending.pop(key, None)
                if fut is not None and not fut.done():
                    fut.set_result(msg)
                    continue
                if msg.cmd == EVENT and self.on_event:
                    self.on_event(self.text(msg))
                    continue
                queue = self._streams.get(key)
                if queue is not None:
                    await queue.put(msg)  # a full queue holds the reader: TCP slows the NVR down
        except (asyncio.IncompleteReadError, ConnectionError, OSError) as exc:
            err = exc
        except BcError as exc:
            err = exc
        except asyncio.CancelledError:
            err = None
        finally:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(BcError("NVR connection closed"))
            self._pending.clear()
            for queue in list(self._streams.values()):
                try:
                    queue.put_nowait(None)
                except asyncio.QueueFull:
                    pass
            self.closed.set()
            if err is not None:
                _LOGGER.debug("Baichuan connection to %s ended: %s %s", self.host, type(err).__name__, err)

    def _abort(self) -> None:
        """Give up on a connection that stopped answering: the next user connects again."""
        self.closed.set()
        if self._writer is not None:
            self._writer.close()

    async def close(self) -> None:
        if self._key and self._hashes and self._writer and not self.closed.is_set():
            try:
                user, password = self._hashes
                await self.request(CMD_LOGOUT, LOGOUT_XML.format(user=user, password=password), timeout=2)
            except (BcError, asyncio.TimeoutError):
                pass
        if self._writer is not None:
            self._writer.close()
            try:
                await asyncio.wait_for(self._writer.wait_closed(), 2)
            except (OSError, asyncio.TimeoutError):
                pass
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    # ── messages ──
    def _next_seq(self) -> int:
        self._seq = (self._seq + 1) % 0x1000000
        return self._seq

    async def request(
        self,
        cmd: int,
        body: str = "",
        *,
        ch_id: int = HOST_CH,
        ext: str = "",
        cls: bytes = CLS_MODERN,
        enc: str = "aes",
        stream: asyncio.Queue | None = None,
        timeout: float | None = None,
        seq: int | None = None,
    ) -> Msg:
        if self._writer is None or self.closed.is_set():
            raise BcError("not connected")
        seq = self._next_seq() if seq is None else seq & 0xFFFFFF
        ext_b, body_b = ext.encode("utf8"), body.encode("utf8")
        if enc == "aes":
            if self._key is None:
                raise BcError("not logged in")
            ext_e, body_e = aes(self._key, ext_b, True), aes(self._key, body_b, True)
        else:
            ext_e, body_e = bc_crypt(ext_b, ch_id), bc_crypt(body_b, ch_id)
        size = len(ext_e) + len(body_e)
        mess_id = (ch_id & 0xFF) | (seq << 8)
        if cls == CLS_LEGACY:
            header = MAGIC + struct.pack("<III", cmd, size, mess_id) + bytes.fromhex("12dc") + cls
        else:
            header = MAGIC + struct.pack("<III", cmd, size, mess_id) + b"\x00\x00" + cls + struct.pack("<I", len(ext_e))
        key = (cmd, ch_id & 0xFF, seq)
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[key] = fut
        if stream is not None:
            self._streams[key] = stream
        self._writer.write(header + ext_e + body_e)
        try:
            await self._writer.drain()
            msg = await asyncio.wait_for(fut, timeout or self._timeout)
        except asyncio.TimeoutError:
            self._pending.pop(key, None)
            self._streams.pop(key, None)
            self._abort()
            raise BcError(f"cmd {cmd}: no reply from the NVR") from None
        except (ConnectionError, OSError):
            self._streams.pop(key, None)
            raise BcError(f"cmd {cmd}: connection lost") from None
        if msg.status not in (200, 201, 300):
            self._streams.pop(key, None)
            if msg.status == 401:
                raise BcAuthError(f"cmd {cmd}: refused (401)")
            raise BcError(f"cmd {cmd}: status {msg.status}")
        return msg

    async def send_media(self, cmd: int, ext: str, payload: bytes, *, ch_id: int, seq: int) -> None:
        """A one-way message: an AES-encrypted extension, then binary sent as is (talk audio). No reply is awaited."""
        if self._writer is None or self.closed.is_set():
            raise BcError("not connected")
        if self._key is None:
            raise BcError("not logged in")
        ext_e = aes(self._key, ext.encode("utf8"), True)
        mess_id = (ch_id & 0xFF) | ((seq & 0xFFFFFF) << 8)
        header = MAGIC + struct.pack("<III", cmd, len(ext_e) + len(payload), mess_id) + b"\x00\x00" + CLS_MODERN
        self._writer.write(header + struct.pack("<I", len(ext_e)) + ext_e + payload)
        try:
            await self._writer.drain()
        except (ConnectionError, OSError):
            raise BcError(f"cmd {cmd}: connection lost") from None

    def release(self, cmd: int, ch_id: int, seq: int) -> None:
        """Stop routing further replies to a request's stream queue."""
        self._streams.pop((cmd, ch_id & 0xFF, seq & 0xFFFFFF), None)

    def text(self, msg: Msg) -> str:
        """The XML of a reply (AES after login, Reolink's XOR cipher before)."""
        data = msg.ext
        if not data:
            return ""
        if self._key is not None:
            try:
                out = aes(self._key, data, False).decode("utf8")
                if out.startswith("<?xml"):
                    return out
            except UnicodeDecodeError:
                pass
        try:
            out = bc_crypt(data, msg.ch).decode("utf8")
        except UnicodeDecodeError:
            out = ""
        return out

    def decrypt_payload(self, msg: Msg) -> bytes:
        """A replay packet's binary, with its encrypted prefix (`<encryptLen>`) decrypted."""
        payload = msg.payload
        if not payload or self._key is None or not msg.ext:
            return payload
        xml = self.text(msg)
        m = re.search(r"<encryptLen>(\d+)</encryptLen>", xml)
        if not m:
            return payload
        n = int(m.group(1))
        pos_m = re.search(r"<encryptPos>(\d+)</encryptPos>", xml)
        pos = int(pos_m.group(1)) if pos_m else 0
        if n <= 0 or pos + n > len(payload):
            return payload
        return payload[:pos] + aes(self._key, payload[pos : pos + n], False) + payload[pos + n :]

    # ── login ──
    async def login(self) -> None:
        msg = await self.request(CMD_LOGIN, cls=CLS_LEGACY, enc="bc")
        xml = bc_crypt(msg.ext + msg.payload, msg.ch).decode("utf8", "replace")
        if "<sigVer>v3</sigVer>" in xml:
            raise BcAuthError("the NVR is an 'account device', which blocks local logins")
        nonce = re.search(r"<nonce>([^<]+)</nonce>", xml)
        if not nonce:
            raise BcError("no nonce in the NVR's reply")
        n = nonce.group(1)
        user, password = md5_modern(f"{self._username}{n}"), md5_modern(f"{self._password}{n}")
        try:
            await self.request(CMD_LOGIN, LOGIN_XML.format(user=user, password=password), enc="bc")
        except BcAuthError:
            raise BcAuthError("login refused") from None
        self._key = md5_modern(f"{n}-{self._password}")[:16].encode("utf8")
        self._hashes = (user, password)

    # ── replay ──
    async def replay(self, channel: int, file_id: str, stream: str, at_local: datetime | None, speed: int = 1) -> "Replay":
        """Start playing a recording (positioned at `at_local`, the NVR's local time), and return its packets."""
        ch_id = channel + 1
        if at_local is not None:
            # As the app sends it: no extension; it positions the next replay of this channel.
            await self.request(CMD_SEEK, SEEK_XML.format(channel=channel, seq=int(time.time()), t=at_local), ch_id=ch_id)
        queue: asyncio.Queue = asyncio.Queue(maxsize=48)
        body = START_XML.format(channel=channel, file_id=file_id, sub=1 if stream == "sub" else 0, speed=speed, stream_type=stream_type_of(stream))
        msg = await self.request(CMD_REPLAY, body, ch_id=ch_id, ext=CHANNEL_EXT.format(channel=channel), stream=queue)
        return Replay(self, channel, stream, (CMD_REPLAY, ch_id & 0xFF, msg.seq), queue, msg)

    async def stop_replay(self, channel: int, stop_name: str, stream: str) -> None:
        await self.request(
            CMD_REPLAY_STOP,
            STOP_XML.format(channel=channel, name=stop_name, stream_type=stream_type_of(stream)),
            ch_id=channel + 1,
            ext=CHANNEL_EXT.format(channel=channel),
        )


class Replay:
    """The packets of one replay, as decrypted BcMedia bytes."""

    def __init__(self, client: BcClient, channel: int, stream: str, key: tuple[int, int, int], queue: asyncio.Queue, first: Msg) -> None:
        self.client = client
        self.channel = channel
        self.stream = stream
        self._key = key
        self._queue = queue
        self._first = first
        self._skip_header = not first.payload
        self.ended = False  # the NVR said the recording is over
        self.lost = False  # the connection closed, or the NVR went quiet

    def detach(self) -> None:
        """Stop routing packets here (and unblock the connection's reader)."""
        self.client._streams.pop(self._key, None)
        while not self._queue.empty():
            self._queue.get_nowait()

    async def read(self, idle_timeout: float = 15.0) -> bytes | None:
        """The next chunk of the stream, or None at its end."""
        if self._first is not None:
            first, self._first = self._first, None
            if first.payload and len(first.payload) != REPLAY_HEADER_SIZE:
                return self.client.decrypt_payload(first)
        while True:
            try:
                msg = await asyncio.wait_for(self._queue.get(), idle_timeout)
            except asyncio.TimeoutError:
                self.lost = True
                return None
            if msg is None:
                self.lost = True
                return None
            if msg.status in END_STATUSES:
                self.ended = True
                return None
            data = self.client.decrypt_payload(msg)
            if self._skip_header:
                self._skip_header = False
                if len(data) == REPLAY_HEADER_SIZE and data[2:4] not in (b"dc", b"wb"):
                    continue
            if data:
                return data
