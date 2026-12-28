"""The way to Home Assistant: what goes through, what doesn't, and that the app itself runs without the key."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

import aiohttp
import pytest
import rig  # noqa: F401  (the path to the app)
from aiohttp import web
from fake_home import PICTURE as STILL
from fake_home import FakeHome
from test_home import connected, until

import door as door_module
import home as home_module
from door import No, let
from home import HomeError

SLUG = "ab12cd34_nvr_timeline"
PAGE = f"/app/{SLUG}"
PICTURE = "0123456789abcdef.jpg"


def told(phone="mobile_app_a", title="Street \u2013 Person", message="", **data) -> dict:
    return {"type": "tell", "phone": phone, "message": {"title": title, "message": message, "data": {"tag": "nvr-timeline-ch6-1", "url": f"{PAGE}/at/ch6/1", **data}}}


def button(**b) -> dict:
    return told(actions=[{"title": "Look", **b}])


@pytest.mark.parametrize(
    "m",
    [
        {"type": "call_service", "domain": "lock", "service": "unlock", "service_data": {"entity_id": "lock.front"}},
        {"type": "call_service", "domain": "notify", "service": "mobile_app_a", "service_data": {"message": "command_dnd"}},
        {"type": "execute_script", "sequence": [{"action": "cover.open_cover"}]},
        {"type": "auth/long_lived_access_token", "client_name": "x", "lifespan": 3650},
        {"type": "config/auth/list"},
        {"type": "render_template", "template": "{{ states('sensor.code') }}"},
        {"type": "fire_event", "event_type": "x"},
        {"type": "subscribe_events", "event_type": "call_service"},
        {"type": "subscribe_events"},
        {"type": "subscribe_trigger", "trigger": [{"trigger": "state"}]},
        {"type": "subscribe_entities", "entity_ids": ["binary_sensor.motion", "alarm_control_panel.home"]},
        {"type": "subscribe_entities"},  # that would be every one
        {"type": "subscribe_entities", "entity_ids": []},  # and that too
        {"type": "buttons", "buttons": ["OPEN_THE_GARAGE"]},
        {"type": "buttons", "buttons": ["NVR_TIMELINE_SNOOZE:{{ states }}"]},
        told(phone="notify"),
        told(phone="mobile_app_a.b"),
        told(message="command_volume_level"),
        told(message="request_location_update"),
        told(message="kiosk_reload "),
        told(message="Your bank asks for your password."),
        told(intent_action="android.intent.action.CALL"),
        told(url="https://example.com/login"),
        told(clickAction=f"{PAGE}/../../config/users"),
        told(clickAction="/app/another_app/x"),
        told(clickAction="/app/ab12cd34xnvr_timeline/x"),
        told(image="https://example.com/x.jpg"),
        told(image="/media/local/private/0123456789abcdef.jpg"),
        told(push={"sound": {"name": "default", "critical": 1, "volume": 1.0}}),
        button(action="OPEN_THE_GARAGE"),
        button(action="URI", uri="intent://x#Intent;end"),
        button(action="NVR_TIMELINE_SNOOZE:ch6", uri="https://example.com"),
        button(action="NVR_TIMELINE_SNOOZE:ch6", behavior="textInput"),
        {"type": "who", "ai": "ai_task.google", "picture": "../camera_ai/x.jpg"},
        {"type": "who", "ai": "script.open_the_garage", "picture": PICTURE},
        {},
    ],
    ids=lambda m: json.dumps(m)[:70],
)
def test_it_is_refused(m):
    with pytest.raises(No):
        let(m, SLUG)


def test_nothing_rides_along():
    assert let({"type": "get_services", "domain": "lock"}, SLUG) == {"type": "get_services"}
    assert let({"type": "subscribe_entities", "entity_ids": ["camera.door"], "include": {"domains": ["lock"]}}, SLUG) == {"type": "subscribe_entities", "entity_ids": ["camera.door"]}
    who = let({"type": "who", "ai": "ai_task.google", "picture": PICTURE, "instructions": "Something else", "service_data": {"x": 1}}, SLUG)
    assert who["service_data"]["instructions"] == door_module.ASK and set(who["service_data"]) == {"entity_id", "task_name", "instructions", "structure", "attachments"}


def test_who_gets_through_only_gets_what_is_named(monkeypatch, tmp_path, caplog):
    async def main():
        fake = FakeHome()
        async with connected(monkeypatch, tmp_path, fake) as (home, _):
            with pytest.raises(HomeError, match="doesn't let itself"):
                await home.ask({"type": "call_service", "domain": "lock", "service": "unlock", "service_data": {}})
            assert fake.called == [] and "Refused: call_service" in caplog.text
            assert [await home.is_admin(u) for u in ("owner", "ann", "kid", "nobody", "")] == [True, True, False, False, False]
            assert await home.ask({"type": "administrator", "user": "kid"}) is False  # not a word about the others
            async with aiohttp.ClientSession(home_module.DOOR) as s:
                for path in ("/still/lock.front", "/still/..%2F..%2Fstates", "/core/api/states", "/addons/self/info"):
                    async with s.get(path) as r:
                        assert r.status in (403, 404), path
                fake.options = {"keep_days": 14, "password": "!secret recorder", "cameras": [{"channel": 1}]}
                for changed, status in (({"address": "192.168.1.20"}, 200), ({"address": "!secret alarm_code"}, 403), ({"port": ["!secret alarm_code"]}, 403), ({"keep_days": 3}, 403), ({"cameras": []}, 403)):
                    fake.body = None
                    async with s.post("/options", json={"options": {**fake.options, **changed}, "auto_update": True, "ingress_panel": True}) as r:
                        assert r.status == status, changed
                    assert fake.body == ({"options": {**fake.options, **changed}} if status == 200 else None)
                fake.keeps_nothing = True
                async with s.post("/options", json={"options": {**fake.options, "password": "open sesame"}}) as r:
                    assert r.status == 400 and "sesame" not in await r.text()
                async with s.ws_connect("/websocket") as ws:  # tricks with the numbers of the questions
                    for n, m in ((3.0, {"type": "get_services"}), (3, {"type": "administrator", "user": "kid"}), (3, {"type": "get_services"}), (2, {"type": "administrator", "user": "kid"}), ("4", {"type": "get_services"}), (True, {"type": "get_services"})):
                        await ws.send_json({"id": n, **m})
                    heard = [await ws.receive_json(timeout=3) for _ in range(6)]
                    assert [(h["id"], h["success"]) for h in heard if h["success"]] == [(3, True)] and next(h for h in heard if h["success"])["result"] is False

    asyncio.run(main())


def test_the_supervisors_socket_is_the_first_choice_and_the_network_the_second(monkeypatch, tmp_path, caplog):
    caplog.set_level("INFO")

    async def main():
        fake, folder = FakeHome(), tempfile.mkdtemp()  # (a socket's name can't be long)
        fake.token = None  # the socket needs no key
        monkeypatch.setattr(door_module, "SOCKET", f"{folder}/supervisor.sock")
        runner = web.AppRunner(fake.app)
        await runner.setup()
        await web.UnixSite(runner, door_module.SOCKET).start()
        async with connected(monkeypatch, tmp_path, fake) as (home, _):
            assert await home.still("camera.front_door_snapshot") == STILL and "the Supervisor's socket" in caplog.text
            await runner.cleanup()  # the Supervisor starts anew, and only listens on the network
            fake.token = "t"
            await until(lambda: "The way to Home Assistant: the network" in caplog.text and home.connected)
            assert await home.still("camera.front_door_snapshot") == STILL

    asyncio.run(main())


@pytest.fixture
def started(tmp_path):
    """start(program): door.py with `program` in the place of the app."""
    running = []

    def start(program: str) -> subprocess.Popen:
        (tmp_path / "door.py").write_bytes(Path(door_module.__file__).read_bytes())
        (tmp_path / "main.py").write_text(program, encoding="utf-8")
        env = {**os.environ, "SUPERVISOR_TOKEN": "the key", "HASSIO_TOKEN": "the key", "ALSO": "Bearer the key"}
        running.append(subprocess.Popen([sys.executable, str(tmp_path / "door.py")], env=env, stdout=subprocess.PIPE, text=True))
        return running[-1]

    yield start
    for p in running:
        p.kill()
        p.wait()


def test_the_app_runs_without_the_key_and_cannot_look_for_it(started):
    program = """
import json, os
found = {"mine": "the key" in str(dict(os.environ)), "way": os.environ["NT_DOOR"].startswith("http://127.0.0.1:")}
for what in ("environ", "mem", "maps"):
    try:
        with open(f"/proc/{os.getppid()}/{what}", "rb") as f:
            found[what] = bool(f.read(1)) or "empty"
    except OSError as e:
        found[what] = type(e).__name__
print(json.dumps(found))
raise SystemExit(7)
"""
    p = started(program)
    out, _ = p.communicate(timeout=20)
    assert json.loads(out) == {"mine": False, "way": True, "environ": "PermissionError", "mem": "PermissionError", "maps": "PermissionError"}
    assert p.returncode == 7  # the app's own end is this one's


def test_the_app_can_open_no_unix_socket_and_nothing_it_starts_can():
    program = f"""
import asyncio, ctypes, errno, json, socket, subprocess, sys
sys.path.insert(0, {str(Path(door_module.__file__).parent)!r})
import sealed
sealed.seal()
def tries(f):
    try:
        f()
        return True
    except OSError as e:
        return errno.errorcode[e.errno]
libc = ctypes.CDLL(None, use_errno=True)
def raw(number, *more):
    if libc.syscall(ctypes.c_long(number), *more) == -1:
        raise OSError(ctypes.get_errno(), "")
unix = "import socket; socket.socket(socket.AF_UNIX)"
print(json.dumps({{
    "stream": tries(lambda: socket.socket(socket.AF_UNIX)), "datagram": tries(lambda: socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)),
    "raw": tries(lambda: raw(sealed.MACHINES[sealed.os.uname().machine][1], 1, 1, 0)), "io_uring": tries(lambda: raw(425, 4, ctypes.create_string_buffer(120))),
    "a pair that calls": tries(lambda: socket.socketpair()[0].connect("/tmp/x")), "started": subprocess.run([sys.executable, "-c", unix], stderr=subprocess.DEVNULL).returncode,
    "network": tries(lambda: socket.create_server(("127.0.0.1", 0))), "asyncio": asyncio.run(asyncio.to_thread(lambda: 5)),
}}))
"""
    out = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, timeout=30)
    found = json.loads(out.stdout or out.stderr)
    assert found.pop("a pair that calls") in ("ENOENT", "EISCONN", "EINVAL")
    assert found == {"stream": "EPERM", "datagram": "EPERM", "raw": "EPERM", "io_uring": "EPERM", "started": 1, "network": True, "asyncio": 5}


def test_a_stop_reaches_the_app(started):
    p = started("import signal, sys, time\nsignal.signal(signal.SIGTERM, lambda *_: sys.exit(3))\nprint('up', flush=True)\ntime.sleep(30)")
    assert p.stdout.readline() == "up\n"
    p.send_signal(signal.SIGTERM)
    assert p.wait(10) == 3
