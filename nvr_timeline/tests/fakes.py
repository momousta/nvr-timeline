"""Fakes shared by the tests: a Reolink NVR speaking the HTTP API subset the add-on uses."""

from __future__ import annotations

import asyncio
import json

from aiohttp import web

PASSWORD = "s3cret-Pa55"
USERNAME = "admin"


class FakeNvr:
    """Login, GetTime, Search and Logout, and whatever `answers` says."""

    def __init__(self, search_files: list[dict] = ()) -> None:
        self.search_files = search_files
        self.tokens: set[str] = set()
        self.logins = 0
        self.logouts = 0
        self.searches: list[dict] = []
        self.full = False  # nobody else can log in
        self.expire_next = False
        self.busy_searches = 0  # answer that many Searches with -17 ("rcv failed")
        self._searching = False
        self.answers: dict = {}  # what it answers to the other commands: cmd -> value, or a function of the command's param
        self.asked: list[tuple[str, dict]] = []
        self.app = web.Application()
        self.app.router.add_post("/cgi-bin/api.cgi", self.api)
        self.app.router.add_get("/cgi-bin/api.cgi", self._snap)
        self.photo, self.photos = b"", []  # what a camera shows; whose was asked for

    async def _snap(self, request: web.Request) -> web.Response:
        if request.query.get("token") not in self.tokens:
            return web.json_response([{"cmd": "Snap", "code": 1, "error": {"detail": "please login first", "rspCode": -6}}])
        self.photos.append(int(request.query["channel"]))
        return web.Response(body=self.photo, content_type="image/jpeg")

    async def api(self, request: web.Request) -> web.Response:
        cmd = request.query.get("cmd")
        body = json.loads(await request.text())
        if cmd == "Login":
            if self.full:
                return web.json_response([{"cmd": "Login", "code": 1, "error": {"detail": "max session", "rspCode": -5}}])
            user = body[0]["param"]["User"]
            if user["userName"] != USERNAME or user["password"] != PASSWORD:
                return web.json_response([{"cmd": "Login", "code": 1, "error": {"detail": "login failed", "rspCode": -7}}])
            self.logins += 1
            token = f"tok{self.logins}"
            self.tokens.add(token)
            return web.json_response([{"cmd": "Login", "code": 0, "value": {"Token": {"leaseTime": 3600, "name": token}}}])
        token = request.query.get("token")
        if self.expire_next:
            self.expire_next = False
            self.tokens.discard(token)
        if token not in self.tokens:
            return web.json_response([{"cmd": cmd, "code": 1, "error": {"detail": "please login first", "rspCode": -6}}])
        if cmd in self.answers or len(body) > 1:
            return web.json_response([self._answer(b) for b in body])
        if cmd == "Logout":
            self.logouts += 1
            self.tokens.discard(token)
            return web.json_response([{"cmd": "Logout", "code": 0, "value": {"rspCode": 200}}])
        if cmd == "GetTime":
            return web.json_response([{"cmd": "GetTime", "code": 0, "value": {
                "Dst": {"enable": 1, "offset": 1},
                "Time": {"isDst": 0, "timeZone": 18000, "year": 2026, "mon": 10, "day": 19, "hour": 10, "min": 0, "sec": 0},
            }}])
        if cmd == "Search":
            # Like the NVR: one Search at a time; one arriving meanwhile fails with -17.
            if self._searching or self.busy_searches > 0:
                self.busy_searches = max(0, self.busy_searches - 1)
                return web.json_response([{"cmd": cmd, "code": 1, "error": {"detail": "rcv failed", "rspCode": -17}}])
            self._searching = True
            try:
                await asyncio.sleep(0.02)
            finally:
                self._searching = False
            self.searches.append(body[0]["param"]["Search"])
            p = body[0]["param"]["Search"]
            files = [f for f in self.search_files if f["name"].startswith(f"{1 if p['streamType'] == 'sub' else 0}-{p['channel']}-")]
            return web.json_response([{"cmd": "Search", "code": 0, "value": {"SearchResult": {"File": files, "channel": p["channel"]}}}])
        return web.json_response([{"cmd": cmd, "code": 1, "error": {"detail": "not supported", "rspCode": -9}}])

    def _answer(self, b: dict) -> dict:
        cmd, param = b["cmd"], b.get("param") or {}
        self.asked.append((cmd, param))
        value = self.answers.get(cmd)
        value = value(param) if callable(value) else value
        if value is None:
            return {"cmd": cmd, "code": 1, "error": {"detail": "not support", "rspCode": -9}}
        return {"cmd": cmd, "code": 0, "value": value}


def options(host: str, port: int, bc_port: int = 9000) -> dict:
    """What somebody typed into the add-on's options."""
    return {"address": host, "port": port, "username": USERNAME, "password": PASSWORD, "media_port": bc_port}


def search_entry(name: str, start_local: tuple, end_local: tuple, start_utc: tuple | None, size: int = 1000) -> dict:
    def rt(t):
        return {"year": t[0], "mon": t[1], "day": t[2], "hour": t[3], "min": t[4], "sec": t[5]}

    f = {"name": name, "StartTime": rt(start_local), "EndTime": rt(end_local), "size": str(size), "type": "sub"}
    if start_utc:
        f["PlaybackTime"] = rt(start_utc)
    return f
