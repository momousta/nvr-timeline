"""A small client for the HTTP API of a Reolink recorder (or a single camera): one login, shared by everything here.

Only the official HTTP API is used, with the address and login in the add-on's options. The password and the session
token never appear in a log line or an error message.

What this relies on, as seen on an NVS8:
- `Search` returns, per file: the native name, local `StartTime`/`EndTime`, the UTC `PlaybackTime`, and an
  approximate size.
- The NVR drops kept-alive connections, so every request uses a fresh one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Callable

import aiohttp

_LOGGER = logging.getLogger("nvr_timeline.reolink")

NAME_RE = re.compile(r"^[01]-\d{1,2}-\d-\d{14}-\d{5}$")
# Native names carry the UTC start: <stream>-<channel>-0-01YYMMDDhhmmss-00000, month counted from 0.
NAME_TIME_RE = re.compile(r"^[01]-\d{1,2}-\d-01(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})-\d{5}$")
STREAMS = ("sub", "main")
USUAL = {"http": 80, "https": 443}
LOGIN_RSP_CODES = {-6, -12}  # "please login first", "invalid token"
MAX_SESSIONS = -5
PHOTO_S = 8.0
LOGIN_WAIT_S = 0.6  # a recorder refuses even a login it has just given now and then: it needs a moment
BUSY_RSP_CODES = {-17}  # "rcv failed": it answers one Search at a time
# A day's list of recordings is searched again after this. A moment it doesn't cover (a newer file) is searched for
# at once anyway, so it can be long: finished recordings don't change.
DAY_TTL_S = 3 * 3600
FINISHED_MS = 60_000  # a listed recording that ended this long before the search won't change any more
# A recording still being written is used as listed for a moment this far inside the part it had then (its new end
# is searched for past that): the half hour being recorded is what gets watched most.
INSIDE_MS = 60_000
# The NVR lists what it is writing up to ~5 s behind, and a new recording ~6 s after its start.
FILED_MS = 8_000
WARM_DELAY_S = 2.0


class NvrError(Exception):
    """The NVR could not be reached or refused a request (message is safe to show and log)."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class NvrAuthError(NvrError):
    """The login in the options was rejected, or there is none."""


class NvrGoneError(NvrError):
    """Nothing answered. `closed`: something is at that address, but this port of it is shut."""

    def __init__(self, message: str, closed: bool = False) -> None:
        super().__init__(message)
        self.closed = closed


class NvrPortError(NvrError):
    """It answers, but a port this app needs is off."""


@dataclass(frozen=True)
class Credentials:
    host: str
    port: int
    use_https: bool
    username: str
    password: str
    bc_port: int = 9000  # the NVR's own protocol (Baichuan)

    def __repr__(self) -> str:  # never print the secrets
        return f"Credentials(host={self.host!r}, port={self.port}, https={self.use_https}, bc_port={self.bc_port})"


@dataclass(frozen=True)
class Recording:
    name: str
    channel: int
    stream: str
    start_ms: int
    end_ms: int
    size: int

    @property
    def duration_s(self) -> float:
        return max(0.0, (self.end_ms - self.start_ms) / 1000)


def address(options: dict) -> tuple[str, str]:
    """The recorder's host, and its port if that was typed too. ("": there is none yet)"""
    host = re.sub(r"^\w+://", "", str(options.get("address") or "").strip()).rpartition("@")[2]  # copied from a browser, perhaps with a login in it
    return re.match(r"([\w.-]*):?(\d*)", host).groups()


def load_credentials(options: dict) -> Credentials:
    """The NVR's address and login, as typed into the add-on's options."""
    username, password = (str(options.get(k) or "") for k in ("username", "password"))
    host, port = address(options)
    if not (host and username and password):
        raise NvrAuthError("no address or login yet")
    use_https = bool(options.get("https"))
    return Credentials(
        host=host,
        port=int(options.get("port") or port or USUAL["https" if use_https else "http"]),
        use_https=use_https,
        username=username,
        password=password,
        bc_port=int(options.get("media_port") or 9000),
    )


def stream_of(name: str) -> str:
    return "main" if name.startswith("0-") else "sub"


def channel_of(name: str) -> int:
    return int(name.split("-")[1])


def _rt(dt: datetime) -> dict:
    return {"year": dt.year, "mon": dt.month, "day": dt.day, "hour": dt.hour, "min": dt.minute, "sec": dt.second}


def _from_rt(v: dict) -> datetime:
    return datetime(int(v["year"]), int(v["mon"]), int(v["day"]), int(v["hour"]), int(v["min"]), int(v["sec"]))


def utc_from_name(name: str) -> datetime | None:
    m = NAME_TIME_RE.match(name)
    if not m:
        return None
    yy, mo, dd, hh, mi, ss = (int(x) for x in m.groups())
    try:
        return datetime(2000 + yy, mo + 1, dd, hh, mi, ss, tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_search_file(f: dict, channel: int, stream: str, utc_offset_s: int) -> Recording | None:
    """One Search result entry -> Recording, in UTC. `utc_offset_s` is the NVR's local time minus UTC."""
    name = str(f.get("name", ""))
    if not NAME_RE.match(name):
        return None
    try:
        start_local = _from_rt(f["StartTime"])
        end_local = _from_rt(f["EndTime"])
    except (KeyError, TypeError, ValueError):
        return None
    duration = max(timedelta(0), end_local - start_local)
    start_utc = None
    if isinstance(f.get("PlaybackTime"), dict):
        try:
            start_utc = _from_rt(f["PlaybackTime"]).replace(tzinfo=timezone.utc)
        except (KeyError, TypeError, ValueError):
            start_utc = None
    if start_utc is None:
        start_utc = utc_from_name(name)
    if start_utc is None:
        start_utc = (start_local - timedelta(seconds=utc_offset_s)).replace(tzinfo=timezone.utc)
    start_ms = int(start_utc.timestamp() * 1000)
    try:
        size = int(f.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return Recording(name, channel, stream, start_ms, start_ms + int(duration.total_seconds() * 1000), size)


def local_days(t_ms: int, utc_offset_s: int) -> list[date]:
    """The NVR-local day of a moment, with its neighbour when the moment is within 10 minutes of midnight."""
    t_local = datetime.fromtimestamp(t_ms / 1000, tz=timezone.utc).replace(tzinfo=None) + timedelta(seconds=utc_offset_s)
    days = [t_local.date()]
    if (t_local - timedelta(minutes=10)).date() != t_local.date():
        days.insert(0, t_local.date() - timedelta(days=1))
    if (t_local + timedelta(minutes=10)).date() != t_local.date():
        days.append(t_local.date() + timedelta(days=1))
    return days


BOUNDARY_MS = 2_000
LONGEST_FILE_MS = 31 * 60_000


def pick_recording(recs: list[Recording], t_ms: int, tolerance_ms: int = 120_000, hop: bool = True) -> Recording | None:
    """The recording that contains the moment, else the next one starting within the tolerance.

    A moment in the last 2 s of a file whose successor starts right after (files are cut at :00 and :30) gets the
    successor: there is hardly a keyframe left, and what is meant is what comes then.
    """
    recs = sorted({r.name: r for r in recs}.values(), key=lambda r: r.start_ms)
    for i, r in enumerate(recs):
        if r.start_ms <= t_ms < r.end_ms:
            nxt = recs[i + 1] if i + 1 < len(recs) else None
            if hop and nxt and r.end_ms - t_ms <= BOUNDARY_MS and nxt.start_ms - t_ms <= BOUNDARY_MS:
                return nxt
            return r
    for r in recs:
        if t_ms < r.start_ms <= t_ms + tolerance_ms:
            return r
    return None


class NvrClient:
    def __init__(self, credentials: Callable[[], Credentials], timeout: float = 20) -> None:
        self._credentials = credentials
        self._creds: Credentials | None = None
        self._timeout = timeout
        self._session: aiohttp.ClientSession | None = None
        self._token: str | None = None
        self._token_until = 0.0
        self._login_lock = asyncio.Lock()
        self._offset: int | None = None
        self._offset_at = 0.0
        self._search_lock = asyncio.Lock()
        # (channel, stream, local day) -> (monotonic and wall-clock ms of the search, its recordings)
        self._days: dict[tuple[int, str, date], tuple[float, int, list[Recording]]] = {}
        self._warming: set[asyncio.Task] = set()
        self._day_tasks: dict[tuple[int, str, date], asyncio.Future] = {}  # searches under way, shared
        self.searches = 0
        self.last_error = ""
        self.last_ok = 0.0

    @property
    def host(self) -> str:
        return (self._creds or self._credentials()).host

    @property
    def username(self) -> str:
        return (self._creds or self._credentials()).username

    def forget(self) -> None:
        """Another address or login from now on."""
        self._token = self._creds = None

    async def start(self) -> None:
        connector = aiohttp.TCPConnector(force_close=True, limit=8, ssl=False)
        self._session = aiohttp.ClientSession(connector=connector)

    async def close(self) -> None:
        for task in list(self._warming) + list(self._day_tasks.values()):
            task.cancel()
        try:
            await self.logout()
        finally:
            if self._session:
                await self._session.close()
                self._session = None

    def _base(self) -> str:
        c = self._creds
        if c is None:
            raise NvrError("not logged in")
        return f"{'https' if c.use_https else 'http'}://{c.host}:{c.port}/cgi-bin/api.cgi"

    async def _post(self, cmd: str, body: list, token: str | None) -> list:
        assert self._session is not None
        url = f"{self._base()}?cmd={cmd}" + (f"&token={token}" if token else "")
        timeout = aiohttp.ClientTimeout(total=self._timeout, sock_connect=10)
        for attempt in (1, 2):
            try:
                async with self._session.post(url, json=body, timeout=timeout) as r:
                    text = await r.text()
                    if r.status != 200:
                        raise NvrError(f"{cmd}: HTTP {r.status}")
                    data = json.loads(text)
                    return data if isinstance(data, list) else [data]
            except (aiohttp.ClientConnectionError, asyncio.TimeoutError) as err:
                if attempt == 2:
                    closed = isinstance(getattr(err, "os_error", None), ConnectionRefusedError)
                    raise NvrGoneError(f"{cmd}: NVR unreachable ({type(err).__name__})", closed) from None
                await asyncio.sleep(0.4)
            except (aiohttp.ClientError, ValueError) as err:  # (its own words would name the address, with the session token)
                raise NvrError(f"{cmd}: unexpected reply ({type(err).__name__})") from None
        raise NvrError(f"{cmd}: failed")

    async def _login(self) -> str:
        self._creds = c = self._credentials()
        body = [{"cmd": "Login", "param": {"User": {"Version": "0", "userName": c.username, "password": c.password}}}]
        reply = (await self._post("Login", body, None))[0]
        if reply.get("code") != 0:
            err = reply.get("error") or {}
            if err.get("rspCode") == MAX_SESSIONS:
                raise NvrError("too many are logged in to it at the moment. It is asked again by itself", MAX_SESSIONS)
            raise NvrAuthError(f"login failed: {err.get('detail', 'rejected')}")
        token = reply["value"]["Token"]
        self._token = str(token["name"])
        self._token_until = time.monotonic() + max(60, int(token.get("leaseTime", 3600)) - 120)
        _LOGGER.info("Logged in to the NVR at %s", c.host)
        return self._token

    async def _token_value(self) -> str:
        async with self._login_lock:
            if self._token and self._creds and time.monotonic() < self._token_until:  # (no creds: forgotten while it logged in)
                return self._token
            return await self._login()

    def _drop_token(self, token: str) -> None:
        if self._token == token:
            self._token = None

    async def call(self, cmd: str, param: dict, action: int = 0) -> dict:
        try:
            return await self._call(cmd, param, action)
        except NvrError as err:
            self.last_error = str(err)
            raise

    async def _call(self, cmd: str, param: dict, action: int) -> dict:
        body = [{"cmd": cmd, "action": action, "param": param}]
        for attempt in (1, 2, 3):
            token = await self._token_value()
            reply = (await self._post(cmd, body, token))[0]
            if reply.get("code") == 0:
                self.last_ok = time.time()
                self.last_error = ""
                return reply.get("value") or {}
            err = reply.get("error") or {}
            if err.get("rspCode") in LOGIN_RSP_CODES and attempt < 3:
                self._drop_token(token)
                await asyncio.sleep(LOGIN_WAIT_S * (attempt - 1))
                continue
            raise NvrError(f"{cmd}: {err.get('detail', 'error')} ({err.get('rspCode')})", err.get("rspCode"))
        raise NvrError(f"{cmd}: not logged in")

    async def many(self, commands: list[tuple[str, dict, int]]) -> list[dict | NvrError]:
        """Several commands in one request, which costs the recorder no more than one. -> each one's value, or its error."""
        body = [{"cmd": cmd, "action": action, "param": param} for cmd, param, action in commands]
        for attempt in (1, 2, 3):
            token = await self._token_value()
            replies = await self._post(commands[0][0], body, token)
            if attempt < 3 and any((r.get("error") or {}).get("rspCode") in LOGIN_RSP_CODES for r in replies):
                self._drop_token(token)
                await asyncio.sleep(LOGIN_WAIT_S * (attempt - 1))
                continue
            break
        self.last_ok = time.time()
        out: list[dict | NvrError] = []
        for n, (cmd, _, _) in enumerate(commands):
            r = replies[n] if n < len(replies) else {}
            err = r.get("error") or {}
            out.append((r.get("value") or {}) if r.get("code") == 0 else NvrError(f"{cmd}: {err.get('detail', 'no answer')}", err.get("rspCode")))
        return out

    async def photo(self, channel: int) -> bytes:
        """What a camera shows now, as sharp as it gets: a JPEG."""
        assert self._session is not None
        for _ in (1, 2):
            token = await self._token_value()
            url = f"{self._base()}?cmd=Snap&channel={channel}&rs={secrets.token_hex(4)}&token={token}"
            try:
                async with self._session.get(url, timeout=aiohttp.ClientTimeout(total=PHOTO_S)) as r:
                    body = await r.read()
            except (aiohttp.ClientError, asyncio.TimeoutError) as err:  # (its own words would name the address, with the session token)
                raise NvrError(f"Snap: {type(err).__name__}") from None
            if body.startswith(b"\xff\xd8"):
                return body
            try:
                code = json.loads(body)[0]["error"]["rspCode"]
            except (ValueError, LookupError, TypeError):
                code = None
            if code not in LOGIN_RSP_CODES:
                break
            self._drop_token(token)
        raise NvrError("Snap: no picture")

    async def logout(self) -> None:
        token, self._token = self._token, None
        if not token or not self._session or not self._creds:
            return
        try:
            await self._post("Logout", [{"cmd": "Logout", "param": {}}], token)
        except NvrError:
            pass

    def cached_offset(self) -> int:
        """The last known NVR local time minus UTC (0 before the first GetTime)."""
        return self._offset or 0

    async def utc_offset(self) -> int:
        """NVR local time minus UTC, in seconds (refreshed hourly)."""
        if self._offset is not None and time.monotonic() - self._offset_at < 3600:
            return self._offset
        value = await self.call("GetTime", {})
        t = value.get("Time") or {}
        dst = value.get("Dst") or {}
        offset = -int(t.get("timeZone", 0))
        if t.get("isDst") and dst.get("enable"):
            offset += int(dst.get("offset", 1)) * 3600
        self._offset, self._offset_at = offset, time.monotonic()
        return offset

    async def search(self, channel: int, stream: str, start: datetime, end: datetime) -> list[Recording]:
        param = {"Search": {"channel": channel, "onlyStatus": 0, "streamType": stream, "StartTime": _rt(start), "EndTime": _rt(end)}}
        for attempt in (1, 2, 3):
            try:
                async with self._search_lock:
                    self.searches += 1
                    value = await self.call("Search", param)
                break
            except NvrError as err:
                if err.code not in BUSY_RSP_CODES or attempt == 3:
                    raise
                await asyncio.sleep(0.3 * attempt)
        offset = await self.utc_offset()
        files = (value.get("SearchResult") or {}).get("File") or []
        out = []
        for f in files:
            rec = parse_search_file(f, channel, stream, offset)
            if rec and rec.stream == stream_of(rec.name) and channel_of(rec.name) == channel:
                out.append(rec)
        if files and not out:  # other models may name them otherwise: say so, or it looks as if nothing was recorded
            raise NvrError(f"its recordings have names this app doesn't know yet, like {str(files[0].get('name'))[:80]!r}")
        return out

    async def find(
        self, channel: int, stream: str, t_ms: int, fresh: bool = False, hop: bool = True, warm_other: bool = True
    ) -> Recording | None:
        """The recording to play for a moment. A whole day is searched at once (as fast as an hour)
        and kept: a later moment of that day is then found without asking the NVR when its recording had
        finished by the search, or the moment lies well inside the part recorded by then."""
        offset = await self.utc_offset()
        days = local_days(t_ms, offset)
        held = [self._held_day(channel, stream, d) for d in days]
        if not fresh and all(h is not None for h in held):
            rec = pick_recording([r for h in held if h for r in h[2]], t_ms, hop=hop)
            searched = min(h[1] for h in held if h)
            if rec is not None and (rec.end_ms <= searched - FINISHED_MS or t_ms <= rec.end_ms - INSIDE_MS):
                return rec
        recs: list[Recording] = []
        for d in days:
            recs += await self._search_day(channel, stream, d)
        if warm_other:
            self._warm(channel, "main" if stream == "sub" else "sub", days)
        return pick_recording(recs, t_ms, hop=hop)

    def being_written(self, channel: int, stream: str, t_ms: int) -> Recording | None:
        """The last one on the list, when a moment lies within a file's length of its start: the listed end of the one being written
        runs behind, and a replay sends what there is. None: that day isn't on the list."""
        recs = [r for (ch, st, day), _ in self._days.items() if (ch, st) == (channel, stream) and (held := self._held_day(ch, st, day)) for r in held[2]]
        last = max(recs, key=lambda r: r.start_ms, default=None)
        return last if last and last.start_ms <= t_ms < last.start_ms + LONGEST_FILE_MS else None

    async def between(self, channel: int, stream: str, from_ms: int, to_ms: int) -> list[Recording]:
        """The recordings that hold some of a stretch, in order. The NVR is asked again only when its list is from
        before the stretch was filed (FILED_MS after its end)."""
        offset = await self.utc_offset()
        recs: dict[str, Recording] = {}
        for d in sorted({d for t in (from_ms, to_ms) for d in local_days(t, offset)}):
            held = self._held_day(channel, stream, d)
            if held is not None and held[1] >= to_ms + FILED_MS:
                listed = held[2]
            else:
                listed = await self._search_day(channel, stream, d)
            for r in listed:
                if r.end_ms > from_ms and r.start_ms < to_ms and (r.name not in recs or r.end_ms > recs[r.name].end_ms):
                    recs[r.name] = r
        return sorted(recs.values(), key=lambda r: r.start_ms)

    def _held_day(self, channel: int, stream: str, day: date):
        held = self._days.get((channel, stream, day))
        return held if held is not None and time.monotonic() - held[0] < DAY_TTL_S else None

    async def _search_day(self, channel: int, stream: str, day: date) -> list[Recording]:
        """A day's recordings from the NVR; asked once when several want it at the same time."""
        key = (channel, stream, day)
        task = self._day_tasks.get(key)
        if task is None:
            task = asyncio.ensure_future(self._search_day_now(channel, stream, day))
            self._day_tasks[key] = task
            task.add_done_callback(lambda t, k=key: self._day_tasks.pop(k, None) if self._day_tasks.get(k) is t else None)
        return await asyncio.shield(task)

    async def _search_day_now(self, channel: int, stream: str, day: date) -> list[Recording]:
        at, wall = time.monotonic(), int(time.time() * 1000)
        start = datetime(day.year, day.month, day.day)
        recs = await self.search(channel, stream, start, start.replace(hour=23, minute=59, second=59))
        self._days[(channel, stream, day)] = (at, wall, recs)
        if len(self._days) > 128:
            del self._days[min(self._days, key=lambda k: self._days[k][0])]
        return recs

    def _warm(self, channel: int, stream: str, days: list[date]) -> None:
        """Search the other stream's day too, in a quiet moment: switching Low/High then starts at once."""

        async def run() -> None:
            await asyncio.sleep(WARM_DELAY_S)
            for d in days:
                if self._held_day(channel, stream, d) is None and not self._search_lock.locked():
                    try:
                        await self._search_day(channel, stream, d)
                    except NvrError:
                        return

        if self._session is not None and any(self._held_day(channel, stream, d) is None for d in days):
            task = asyncio.get_running_loop().create_task(run())
            self._warming.add(task)
            task.add_done_callback(self._warming.discard)
