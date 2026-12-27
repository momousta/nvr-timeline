"""The first start: what the page asks for, who may answer, and what is wrong when it doesn't work."""

from __future__ import annotations

import asyncio
import datetime
import ssl
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, unused_port
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fake_home import FakeHome, device
from rig import fakes, fb  # (and the path to the app)
from test_cameras import recorder
from test_home import connected, until

import first as first_module
import main as main_module
from first import FirstStart
from reolink import USUAL, NvrClient, load_credentials
from server import Server

OWNER, KID = {"X-Remote-User-Id": "ann"}, {"X-Remote-User-Id": "kid"}
NVR = [device("nvr", ("reolink", "95270000"), name="NVR", model="NVS8", configuration_url="http://127.0.0.1:80"),
       device("cam", ("reolink", "95270000_ch0"), name="Door", configuration_url="http://127.0.0.1:80/?ch=0", via_device_id="nvr"),
       device("alone", ("reolink", "95270001"), name="A camera", configuration_url="http://192.0.2.9:80")]  # fmt: skip


def certificate(folder) -> ssl.SSLContext:
    """Its own, as a recorder has one."""
    key, name, now = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "recorder")]), datetime.datetime.now(datetime.timezone.utc)
    cert = x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1)).sign(key, hashes.SHA256())
    pem = folder / "recorder.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem)
    return context


class New:
    """A recorder, this app at its first start, and Home Assistant."""

    def __init__(self, tmp_path, fake: FakeHome) -> None:
        self.folder, self.fake = tmp_path, fake
        self.http, self.bc = fakes.FakeNvr(), fb.FakeBaichuan({}, fakes.USERNAME, fakes.PASSWORD)
        self.http.answers = recorder()
        self.port = {"http": unused_port(), "https": unused_port()}
        self.running: list = []
        self.over: set[str] = set()  # how it was asked: "http", "https"

    async def listen(self, name: str) -> None:
        if name in self.port:
            app = web.Application()
            app.router.add_post("/cgi-bin/api.cgi", self._api)
            server = TestServer(app, port=self.port[name])
            self.running.append(server)
            await server.start_server(ssl=certificate(self.folder) if name == "https" else None)

    async def _api(self, request: web.Request) -> web.Response:
        self.over.add(request.scheme)
        return await self.http.api(request)

    async def try_it(self, password=fakes.PASSWORD, address="127.0.0.1", who=OWNER):
        r = await self.page.post("/api/setup", json={"address": address, "username": "admin", "password": password}, headers=who)
        return r.status, (await r.json()).get("message", "")

    async def seen(self, who=OWNER) -> dict:
        return await (await self.page.get("/timeline/cameras.json", headers=who)).json()


@pytest.fixture
def new(monkeypatch, tmp_path):
    """run(test, ports): `ports`: what the recorder says about them; None: nothing."""
    monkeypatch.setattr(main_module, "SOON_S", 0.05)
    monkeypatch.setattr(first_module, "KNOCK_S", 0.5)

    def run(test, ports=None, typed=(), listens=("http",), rtsp_off=False):
        async def main():
            fake = FakeHome()
            async with connected(monkeypatch, tmp_path, fake, phones=[]) as (home, others):
                n = New(tmp_path, fake)
                n.bc_port = await n.bc.start()
                for name, port in n.port.items():
                    monkeypatch.setitem(USUAL, name, port)
                n.bc.on_port = n.listen
                n.bc.ports = ports and {k: (n.port.get(k, 554), on) for k, on in ports.items()}
                if rtsp_off:
                    n.http.answers = recorder(GetNetPort=lambda _p: {"NetPort": {"rtspEnable": int(n.bc.ports["rtsp"][1]), "rtspPort": 554}})
                for name in listens:
                    await n.listen(name)
                options = {"address": "", "username": "admin", "password": "", "keep_days": 30, "media_port": n.bc_port, **dict(typed)}
                nvr = NvrClient(lambda: load_credentials(options), timeout=2)
                await nvr.start()
                timeline, events = others.keeper.timeline, others.keeper.events
                n.options, n.first = options, FirstStart(home, options, nvr)

                async def nothing(*_):
                    pass

                part = SimpleNamespace(use=nothing, cameras=[])
                alerts = SimpleNamespace(use=nothing, shots=SimpleNamespace(tidy=nothing), public=dict)
                n.server = Server("test", "", nvr, part, part, None, SimpleNamespace(prune=lambda: None), timeline, events, None, SimpleNamespace(rotations={}), others, alerts, n.first)
                n.page = TestClient(TestServer(n.server.app()))
                await n.page.start_server()
                look = asyncio.create_task(main_module.look(n.server, nvr, part, part, SimpleNamespace(use=nothing, on=False), SimpleNamespace(use=lambda _c: None, files=None), options))
                try:
                    await test(n)
                finally:
                    look.cancel()
                    await asyncio.gather(look, return_exceptions=True)
                    await n.page.close()
                    await nvr.close()
                    for server in n.running:
                        await server.close()
                    await n.bc.close()

        asyncio.run(main())

    return run


def test_the_first_start_needs_only_the_password(new, monkeypatch, caplog):
    async def test(n):
        n.fake.devices += NVR
        n.fake.flows = [{"handler": "reolink", "context": {"title_placeholders": {"ip_address": "192.0.2.7", "hostname": "Reolink-2"}}}, {"handler": "hue", "context": {}}]
        await n.fake.registry_changed()
        await until(lambda: n.server.asks)
        await asyncio.sleep(0.1)
        d = await n.seen()
        assert d["setup"] == {"may": True, "address": "", "username": "admin", "found": [{"name": "NVR", "address": "127.0.0.1"}, {"name": "Reolink-2", "address": "192.0.2.7"}]} and not d["cameras"]
        assert await n.try_it("wrong") == (422, "The recorder refused this user or password.") and n.options["password"] == "" and n.fake.kept == {}
        assert (await n.try_it())[0] == 200
        await until(lambda: n.server.cameras)
        assert n.options == {"address": "127.0.0.1", "username": "admin", "password": fakes.PASSWORD, "keep_days": 30, "media_port": n.bc_port}
        assert n.fake.kept == {"address": "127.0.0.1", "username": "admin", "password": fakes.PASSWORD, "keep_days": 14}  # what was changed there meanwhile stays
        d = await n.seen()
        assert d["setup"] is None and d["cameras"] and fakes.PASSWORD not in str(d)

    new(test, ports={"http": True, "https": False, "rtsp": True})
    assert fakes.PASSWORD not in caplog.text


def test_only_an_administrator_of_home_assistant_may(new):
    async def test(n):
        await until(lambda: n.server.asks)
        for who in (KID, {}, {"X-Remote-User-Id": "nobody"}):
            assert (await n.seen(who))["setup"] == {"may": False} and (await n.try_it(who=who))[0] == 403
        assert n.http.logins == n.bc.logins == 0 and (await n.seen())["setup"]["may"]

    new(test)


@pytest.mark.parametrize("https", [True, False])
def test_the_ports_of_a_new_recorder_are_switched_on(new, https):
    async def test(n):
        await until(lambda: n.server.asks)
        assert await n.try_it() == (200, "")
        way = "https" if https else "http"
        assert {k for k, (_, on) in n.bc.ports.items() if on} == {way, "rtsp"} and n.options.get("https", False) is https
        await until(lambda: n.server.cameras)

    new(test, ports={"http": False, **({"https": False} if https else {}), "rtsp": False, "onvif": False}, listens=())


def test_what_is_wrong_is_said(new, monkeypatch, caplog):
    monkeypatch.setattr(first_module, "READY_S", 0.0)

    async def test(n):
        await until(lambda: n.server.asks)
        n.bc.may_ports = False  # not an administrator of the recorder
        status, said = await n.try_it()
        assert status == 422 and "its HTTP port is off, and this user may not" in said and "Reolink app" in said
        await n.listen("http")
        n.http.full = True
        assert "Too many are logged in" in (await n.try_it())[1]
        n.http.full = False
        n.fake.keeps_nothing = True
        assert "didn't keep it" in (await n.try_it())[1]
        n.options["media_port"] = unused_port()  # nothing of a Reolink there
        n.http.answers = {"GetDevInfo": None}
        assert "not the way a Reolink recorder does" in (await n.try_it())[1]
        await n.running.pop().close()
        assert (await n.try_it())[1] == "127.0.0.1 is there, but it isn't a Reolink recorder."
        assert (await n.try_it(address="nobody.invalid"))[1].startswith("Nothing answers at nobody.invalid.")
        assert "isn't a Reolink recorder" in (await n.try_it(address="127.0.0.1:99999"))[1]
        assert (await n.try_it(address=" "))[1] == "The address, the user and the password are all needed."

    new(test, ports={"http": False, "rtsp": True}, listens=())
    assert fakes.PASSWORD not in caplog.text


def test_a_port_that_is_off_later_is_switched_on_too(new):
    async def test(n):
        await until(lambda: n.server.cameras and not n.server.problem)
        assert n.bc.ports["rtsp"][1]

    new(test, ports={"http": True, "rtsp": False}, typed={"address": "127.0.0.1", "password": fakes.PASSWORD}, rtsp_off=True)


def test_a_port_that_may_not_be_switched_on_is_named_and_asked_for_once(new):
    async def test(n):
        n.bc.may_ports = False
        await until(lambda: "RTSP port is off" in n.server.problem)
        logins = n.bc.logins
        for _ in range(3):
            n.first.again.set()
            await asyncio.sleep(0.05)
        assert n.bc.logins == logins and not n.server.asks and (await n.seen())["setup"] is None

    new(test, ports={"http": True, "rtsp": False}, typed={"address": "127.0.0.1", "password": fakes.PASSWORD}, rtsp_off=True)


def test_https_stays_when_it_was_chosen_and_is_taken_when_only_that_is_on(new, monkeypatch):
    async def chosen(n):
        await until(lambda: n.server.cameras and not n.server.problem)
        assert n.bc.ports["rtsp"][1] and n.options["https"] and n.fake.kept == {}  # only RTSP was switched on

    typed = {"address": "127.0.0.1", "password": fakes.PASSWORD}
    new(chosen, ports={"http": True, "https": True, "rtsp": False}, typed={**typed, "https": True}, listens=("https",), rtsp_off=True)

    async def only_that(n):
        n.fake.options = {**typed, "password": "!secret recorder", "keep_days": 14}
        await until(lambda: n.server.cameras and not n.server.problem)
        assert n.options["https"] and n.fake.kept == {**n.fake.options, "https": True}  # and the rest is as it was written there

    new(only_that, ports={"http": False, "https": True, "rtsp": True}, typed=typed, listens=("https",))


@pytest.mark.parametrize("ports", [{"http": True, "https": True, "rtsp": True}, {"http": True, "https": False, "rtsp": True}, None])
def test_https_that_was_chosen_is_never_undone(new, monkeypatch, ports):
    monkeypatch.setattr(first_module, "READY_S", 0.0)
    typed = {"address": "127.0.0.1", "https": True}
    listens = ("http",) if ports and not ports["https"] else ("https", "http")

    async def again(n):  # another password, typed on the page
        await until(lambda: n.server.asks)
        assert await n.try_it() == (200, "") and n.options["https"] and n.fake.kept["https"]
        await until(lambda: n.server.cameras and not n.server.problem)

    new(again, ports=ports, typed={**typed, "password": "old"}, listens=listens)
    if not ports or ports["https"]:
        return

    async def switched_on(n):  # it was switched off there meanwhile
        await until(lambda: n.server.cameras and not n.server.problem)
        assert n.bc.ports["https"][1] and n.options["https"] and n.fake.kept == {}

    new(switched_on, ports=ports, typed={**typed, "password": fakes.PASSWORD}, listens=listens)

    async def may_not(n):
        n.bc.may_ports = False
        await until(lambda: n.server.asks)
        assert "its HTTPS port is off, and this user may not" in (await n.try_it())[1] and n.fake.kept == {} and n.http.logins == 0

    new(may_not, ports=ports, typed={**typed, "password": fakes.PASSWORD}, listens=listens)


@pytest.mark.parametrize("saved", [True, False])
def test_https_that_was_only_just_chosen_counts_too(new, saved):
    async def test(n):
        n.fake.options["https"] = saved  # on the Configuration tab, and the app wasn't restarted since; or else:
        await until(lambda: n.server.asks)
        assert await n.try_it(address="127.0.0.1" if saved else " HTTPS://127.0.0.1/") == (200, "")
        await until(lambda: n.server.cameras)
        assert n.over == {"https"} and n.options["https"] and n.fake.kept["https"] and n.options["address"] == "127.0.0.1"

    new(test, ports={"http": True, "https": True, "rtsp": True}, listens=("http", "https"))


def test_a_user_of_the_recorder_who_may_not_see_its_ports_can_use_it_too(new):
    async def test(n):
        await until(lambda: n.server.asks)
        assert await n.try_it() == (200, "") and n.options["https"]
        await until(lambda: n.server.cameras)

    new(test, ports=None, listens=("https",))


def test_a_login_that_is_forgotten_while_it_goes_on_is_done_again(new):
    async def test(n):
        await until(lambda: n.server.cameras)
        n.first.nvr._creds = None  # (forget() came between the question and the answer)
        assert await n.first.nvr.call("GetDevInfo", {})

    new(test, ports={"http": True, "rtsp": True}, typed={"address": "127.0.0.1", "password": fakes.PASSWORD})


def test_a_login_that_is_refused_can_be_typed_again(new):
    async def test(n):
        await until(lambda: n.server.asks)
        d = await n.seen()
        assert "refused the login" in d["problem"] and d["setup"]["address"] == "127.0.0.1" and "old" not in str(d)
        assert (await n.try_it())[0] == 200
        await until(lambda: n.server.cameras)

    new(test, ports={"http": True, "rtsp": True}, typed={"address": "127.0.0.1", "password": "old"})
