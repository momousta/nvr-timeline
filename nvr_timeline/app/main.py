"""NVR Timeline: the cameras of a Reolink recorder on one page. See DOCS.md."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from aiohttp import web  # noqa: E402

import discover  # noqa: E402
from alerts import Alerts  # noqa: E402
from controls import Controls  # noqa: E402
from cut import Cutter, player_clock  # noqa: E402
from events import Events  # noqa: E402
from exports import Exports  # noqa: E402
from first import WHERE, FirstStart, nobody  # noqa: E402
from home import Home  # noqa: E402
from others import Others  # noqa: E402
from past import KeyReader  # noqa: E402
from play import Players  # noqa: E402
from reolink import Credentials, NvrAuthError, NvrClient, NvrError, NvrGoneError, NvrPortError, load_credentials  # noqa: E402
from replay import ReplayJob  # noqa: E402
from server import Server  # noqa: E402
from settings import Settings  # noqa: E402
from shots import Shots  # noqa: E402
from streams import Streams  # noqa: E402
from talk import TalkManager  # noqa: E402
from timeline import Timeline  # noqa: E402

VERSION = os.environ.get("NT_VERSION", "dev")
OPTIONS = os.environ.get("NT_OPTIONS", "/data/options.json")
STATIC = os.environ.get("NT_STATIC", os.path.join(os.path.dirname(os.path.abspath(__file__)), "static"))
EXPORTS = os.environ.get("NT_EXPORTS", "/tmp/exports")  # pictures waiting to be downloaded
DATA = Path(os.environ.get("NT_DATA", "/data"))
PICTURES = DATA / "timeline"
FOR_PHONES = Path(os.environ.get("NT_FOR_PHONES", "/media/nvr_timeline"))  # Home Assistant's media: a phone can only fetch a message's picture from there
PORT = int(os.environ.get("NT_PORT", "8099"))
LOOK_S = 300  # how often it looks for a new camera, or a new name
AGAIN_S = 20
SOON_S = 3  # a port was just switched on
VIDEOS_GB = 5  # room for the videos of cameras without a recorder
_LOGGER = logging.getLogger("nvr_timeline")


def read_options() -> dict:
    try:
        with open(OPTIONS, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def gone(c: Credentials, closed: bool) -> str:
    """The recorder doesn't answer: what to look at."""
    return f"{c.host} is there, but its {'HTTPS' if c.use_https else 'HTTP'} port ({c.port}) is closed. {WHERE}" if closed else nobody(c.host)


async def look(server: Server, nvr: NvrClient, streams: Streams, controls: Controls, timeline: Timeline, events: Events, options: dict) -> None:
    """Find the cameras, and keep up with them. What goes wrong is said on the page."""
    while True:
        wait, odd, ask = AGAIN_S, None, False
        try:
            server.exports.prune()
            await server.alerts.shots.tidy()
            recorder, cameras = await discover.find(nvr, options)
            if cameras != server.cameras:
                await streams.use(cameras)
                server.cameras = controls.cameras = cameras
                server.cutter.rotations = {c.channel: c.rotate for c in cameras if c.rotate}
                events.use(cameras)
                await timeline.use(cameras)
                await server.alerts.use(cameras)
                _LOGGER.info("%s, firmware %s: %d cameras: %s", recorder["model"], recorder["firmware"], len(cameras),
                             ", ".join(f"{c.name} ({c.channel + 1}{'' if c.online else ', away'})" for c in cameras))  # fmt: skip
            await nvr.utc_offset()
            server.recorder, server.problem, wait = recorder, "", LOOK_S
        except NvrAuthError as err:
            problem = "The recorder's address and login are missing." if str(err).startswith("no address") else f"The recorder refused the login ({err})."
            wait, ask = 300, True  # a recorder locks a user out after a few wrong logins
        except (NvrGoneError, NvrPortError) as err:
            there = isinstance(err, NvrPortError) or err.closed
            if there and await server.first.open_ports():
                wait, problem = SOON_S, "Switching on the recorder's ports\u2026"
            else:
                problem, ask = (f"The recorder: {err}.", False) if isinstance(err, NvrPortError) else (gone(load_credentials(options), err.closed), True)
        except NvrError as err:
            problem = (f"Something answers at {nvr.host}, but not the way a Reolink recorder does ({str(err)[7:]}). Is that the recorder's address?"
                       if str(err).startswith("Login: ") else f"The recorder: {err}.")  # fmt: skip
        except Exception as err:  # noqa: BLE001  (another model may answer in a way nobody has seen: say so, and go on)
            odd = err
            problem = f"The recorder answers in a way this app doesn't know yet ({type(err).__name__}). The app's log says more."
        if wait != LOOK_S or server.problem:
            if problem != server.problem:
                _LOGGER.warning("%s", problem, exc_info=odd)
            server.problem = problem
        server.asks = ask
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(server.first.again.wait(), wait)
        server.first.again.clear()


async def run() -> None:
    options = read_options()
    logging.basicConfig(level=str(options.get("log_level") or "info").upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    logging.getLogger("libav").setLevel(logging.ERROR)

    def credentials():
        return load_credentials(options)

    nvr = NvrClient(credentials)
    await nvr.start()
    streams, controls, exports = Streams(credentials), Controls(nvr, credentials), Exports(EXPORTS)
    exports.clear()
    players = Players(nvr, lambda rec: ReplayJob(rec, credentials, credentials().bc_port, nvr.cached_offset()))
    cutter = Cutter(nvr, credentials, exports, {}, lambda name: player_clock(players, name))
    keep = options.get("keep_days")
    past = options.get("past_days")
    keep, past = 30 if keep is None else int(keep), 7 if past is None else int(past)
    reader = KeyReader(nvr, credentials, lambda: players.busy or cutter.busy)
    timeline = Timeline(PICTURES, keep, past, reader, streams.rtsp)
    events = Events(PICTURES, keep, min(keep, past), nvr, credentials, reader)
    await timeline.start()
    await events.start()
    home = Home()
    settings = Settings(DATA / "settings.json", before=PICTURES)
    shots = Shots(FOR_PHONES)
    others = Others(home, settings, timeline, events, shots, round(float(options.get("videos_gb") or VIDEOS_GB) * 1e9))
    await others.keeper.start()
    alerts = Alerts(home, settings, credentials, shots, streams.rtsp)
    others.keeper.on_moved = alerts.happened
    await home.start()
    await alerts.listen()  # to its buttons already: a doorbell's messages don't wait for the recorder
    server = Server(VERSION, STATIC, nvr, streams, controls, TalkManager(credentials), exports, timeline, events, players, cutter, others, alerts, FirstStart(home, options, nvr))
    runner = web.AppRunner(server.app(), access_log=None, shutdown_timeout=3)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    _LOGGER.info("NVR Timeline %s", VERSION)
    tasks = [asyncio.create_task(look(server, nvr, streams, controls, timeline, events, options)), asyncio.create_task(players.run())]

    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    await stop.wait()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await alerts.close()
    await others.close()
    await home.close()
    await events.close()
    await timeline.close()  # what isn't on disk yet comes first: Home Assistant doesn't wait for long
    await cutter.close()
    await players.close()
    await runner.cleanup()
    await streams.close()
    await nvr.close()


if __name__ == "__main__":
    asyncio.run(run())
