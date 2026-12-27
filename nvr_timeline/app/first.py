"""The first start: the recorder's address and login, typed on the page. They are tried at once, and kept where the Configuration tab
has them too.

Home Assistant often knows the recorder already, so its address is there before anybody types. Only an administrator of Home Assistant
may do this.
"""

from __future__ import annotations

import asyncio
import logging
import time

from baichuan import BcAuthError, BcError
from home import Home, HomeError
from ports import open_up
from reolink import MAX_SESSIONS, USUAL, Credentials, NvrAuthError, NvrClient, NvrError, NvrGoneError, load_credentials

_LOGGER = logging.getLogger("nvr_timeline.first")
FOUND_S, MAY_S = 10.0, 60.0  # so long an answer of Home Assistant's counts
KNOCK_S = 4.0
READY_S = 12.0  # so long a port may take that was just switched on
PORTS_S = 600.0  # the ports aren't tried again before
REFUSED = "The recorder refused this user or password."
WHERE = "In the Reolink app: the recorder's settings, Network, Advanced, Port settings (or Server settings)."


def nobody(host: str) -> str:
    return f"Nothing answers at {host}. Is the recorder on, and is that its address?"


async def knock(host: str, port: int) -> bool | None:
    """Is this port open? None: nobody is at that address."""
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), KNOCK_S)
    except ConnectionRefusedError:
        return False
    except (OSError, OverflowError, asyncio.TimeoutError):
        return None
    writer.close()
    return True


class FirstStart:
    """`options`: this app's, changed in place, so whatever asks for the login next has the new one."""

    def __init__(self, home: Home, options: dict, nvr: NvrClient) -> None:
        self.home, self.options, self.nvr = home, options, nvr
        self.again = asyncio.Event()  # look for the cameras now (main.py)
        self._found: tuple[float, list[dict]] = (float("-inf"), [])
        self._may: dict[str, tuple[float, bool]] = {}  # a user of Home Assistant's -> (when that was asked, is it an administrator?)
        self._ports_at = float("-inf")
        self._one = asyncio.Lock()

    # ── for the page, while there are no cameras ──
    async def public(self, user: str) -> dict:
        if not await self.may(user):
            return {"may": False}
        return {"may": True, "address": str(self.options.get("address") or ""), "username": str(self.options.get("username") or "admin"), "found": await self._recorders()}

    async def may(self, user: str) -> bool:
        at, yes = self._may.get(user, (float("-inf"), False))
        if user and time.monotonic() - at > MAY_S:
            try:
                yes = await self.home.is_admin(user)
            except HomeError:
                return False
            self._may[user] = time.monotonic(), yes
        return yes

    async def _recorders(self) -> list[dict]:
        if time.monotonic() - self._found[0] > FOUND_S:
            try:
                self._found = time.monotonic(), await self.home.recorders()
            except HomeError:
                pass  # it isn't there yet: the page asks again
        return self._found[1]

    # ── what was typed ──
    async def connect(self, address: str, username: str, password: str) -> None:
        """Raises NvrError, with words for whoever typed it."""
        async with self._one:
            try:  # https that was chosen stays, wherever that was: the login must not cross the network in plain text then
                https = address.strip().lower().startswith("https://") or bool(self.options.get("https") or (await self.home.options()).get("https"))
            except HomeError:
                raise NvrError("Home Assistant doesn't answer at the moment. Try again in a minute.") from None
            new = {**{k: v for k, v in self.options.items() if k not in ("https", "port")}, "address": address, "username": username.strip(), "password": password}
            try:
                c = load_credentials(new)
            except NvrAuthError:
                raise NvrError("The address, the user and the password are all needed.") from None
            numbers = {c.bc_port, c.port, *USUAL.values()}
            is_open = dict(zip(numbers, await asyncio.gather(*(knock(c.host, p) for p in numbers)), strict=True))
            if not any(is_open.values()):
                raise NvrError(f"{c.host} is there, but it isn't a Reolink recorder." if False in is_open.values() else nobody(c.host))
            how = await self._ways(c, is_open, https)
            new.update(address=c.host, **how)
            await self._try(new)
            await self._keep({k: new[k] for k in ("address", "username", "password")}, how)
            self.again.set()

    @staticmethod
    async def _ways(c: Credentials, is_open: dict[int, bool | None], https: bool) -> dict:
        """How it is asked, where that isn't the usual way: options."""
        try:
            ports, _ = await open_up(c, https)
        except BcAuthError as err:
            raise NvrError(REFUSED if "refused" in str(err) else f"This recorder can't be used: {err}.") from None
        except BcError as err:
            _LOGGER.info("The recorder's ports: %s", err)  # its media port is another one, or this user may not see them: perhaps they are on
            if c.port not in USUAL.values():  # typed with the address
                return {"port": c.port, **({"https": True} if https else {})}
            return {"https": True} if https or is_open[USUAL["https"]] and not is_open[USUAL["http"]] else {}
        return ways(ports, https)

    @staticmethod
    async def _try(options: dict) -> None:
        nvr, until = NvrClient(lambda: load_credentials(options)), time.monotonic() + READY_S
        await nvr.start()
        try:
            while True:
                try:
                    await nvr.call("GetDevInfo", {})
                    return
                except NvrAuthError:
                    raise NvrError(REFUSED) from None
                except NvrGoneError as err:
                    if time.monotonic() > until:
                        port = "HTTPS" if options.get("https") else "HTTP"
                        raise NvrError(f"{nvr.host} is there, but its {port} port is off, and this user may not switch it on. {WHERE}" if err.closed else nobody(nvr.host)) from None
                    await asyncio.sleep(1)
                except NvrError as err:
                    if err.code == MAX_SESSIONS:
                        raise NvrError("Too many are logged in to the recorder at the moment. Try again in a minute.") from None
                    raise NvrError(f"Something answers at {nvr.host}, but not the way a Reolink recorder does.") from None
        finally:
            await nvr.close()

    async def _keep(self, new: dict, how: dict) -> None:
        """`how` (ways) takes the place of what was there of it."""
        try:
            await self.home.keep({**new, **how}, without=("https", "port"))
        except HomeError as err:
            _LOGGER.warning("The login works, but isn't kept: %s", err)
            raise NvrError("The login works, but Home Assistant didn't keep it. Try again, or use this app's Configuration tab.") from None
        for k in ("https", "port"):
            self.options.pop(k, None)
        self.options.update(new, **how)
        self.nvr.forget()

    # ── later ──
    async def open_ports(self) -> bool:
        """It is there, but a port that is needed is off. -> it is worth another look now"""
        if time.monotonic() - self._ports_at < PORTS_S:
            return False
        self._ports_at = time.monotonic()
        try:
            c = load_credentials(self.options)
            ports, missing = await open_up(c, c.use_https)
            if not c.use_https and "https" in ports and "http" not in ports:
                await self._keep({}, ways(ports, https=False))
                return True
            return bool(missing)
        except (BcError, NvrError) as err:
            _LOGGER.info("The recorder's ports stay as they are: %s", err)
        except Exception as err:  # noqa: BLE001  (whatever it was, the search for the cameras goes on)
            _LOGGER.warning("The recorder's ports: %s", type(err).__name__)
        return False


def ways(ports: dict[str, int], https: bool) -> dict:
    """The options that say how it is asked, by the ports that are on. `https`: that was chosen."""
    way = "https" if https or "https" in ports and "http" not in ports else "http"
    port = ports.get(way, USUAL[way])
    return {**({"https": True} if way == "https" else {}), **({"port": port} if port != USUAL[way] else {})}
