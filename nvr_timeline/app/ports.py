"""The recorder's ports. This app needs HTTP or HTTPS, and RTSP, and a new recorder comes with them switched off. Its own protocol
(baichuan.py) is always there, and can switch them on: Home Assistant's Reolink integration does it the same way (reolink_aio, MIT).
"""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET

from baichuan import BcClient, BcError
from reolink import Credentials

_LOGGER = logging.getLogger("nvr_timeline.ports")
CMD_SET_PORT, CMD_PORTS = 36, 37
ON_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<body>
<{name}Port version="1.1">
<enable>1</enable>
</{name}Port>
</body>
"""


def read(xml: str) -> dict[str, tuple[int, bool]]:
    """-> {"http": (80, True), "https": (443, False), ...}: the number of each, and whether it is on."""
    try:
        found = {p.tag.removesuffix("Port").lower(): p for p in ET.fromstring(xml)}
        return {n: (int(p.findtext(f"{n}Port")), p.findtext("enable") == "1") for n, p in found.items() if p.findtext(f"{n}Port")}
    except (ET.ParseError, LookupError, ValueError):
        raise BcError("its list of ports wasn't understood") from None


async def open_up(c: Credentials, https: bool) -> tuple[dict[str, int], list[str]]:
    """Switch on what this app needs and is off: RTSP, and HTTPS when that was chosen (`https`), or when HTTP is off as well.
    -> the ports that are on now, {"https": 443, "rtsp": 554}, and the names of those that were off. Raises BcError."""
    bc = BcClient(c.host, c.bc_port, c.username, c.password)
    try:
        await bc.connect()
        await bc.login()
        ports = read(bc.text(await bc.request(CMD_PORTS)))
        on = {n for n, (_, is_on) in ports.items() if is_on}
        web = ("https",) if https else ("https", "http")
        missing = [] if on & set(web) else [n for n in web if n in ports][:1]
        missing += [n for n in ("rtsp",) if n in ports and n not in on]
        for n in missing:
            await bc.request(CMD_SET_PORT, ON_XML.format(name=n.capitalize()))
            _LOGGER.info("Switched on the recorder's %s port", n.upper())
        return {n: ports[n][0] for n in ports if n in on or n in missing}, missing
    finally:
        await bc.close()
