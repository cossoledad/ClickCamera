"""Offline tests. No camera, SSH, model or board is needed."""
import gzip
import json
import os
import secrets
import threading
import tomllib
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

import server
from engine import validate


ROOT = Path(__file__).parent


def config():
    return tomllib.loads((ROOT / "config.toml").read_text(encoding="utf8"))


def fake_shot():
    z = np.arange(12, dtype="<u2").reshape(3, 4) + 990
    meta = dict(kind="metric", width=4, height=3, total=10, engine="test")
    return meta, b"test", gzip.compress(z.tobytes()), b"small"


class StationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        opts = config()
        opts["server"].update(network="127.0.0.0/8", history=2)
        cls.code = str(secrets.randbelow(90000000)+10000000)
        with (patch.object(server, "Engine") as engine, patch.object(server.Station, "server_bind", cls.bind)):
            old = Path.cwd()
            try:
                os.chdir(ROOT)
                cls.s = server.Station(opts, cls.code+" "+secrets.token_hex(32))
            finally:
                os.chdir(old)
            engine.return_value.cam = opts["camera"]
            engine.return_value.backend = "test"
            engine.return_value.shoot.side_effect = fake_shot
        cls.s.ready = True
        threading.Thread(target=cls.s.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.s.server_close)
        cls.addClassCleanup(cls.s.shutdown)

    @staticmethod
    def bind(station):
        station.server_address = ("127.0.0.1", 0)
        super(server.Station, station).server_bind()

    def request(self, url, body=None, **headers):
        con = HTTPConnection(*self.s.server_address, timeout=5)
        try:
            con.request("GET" if body is None else "POST", url, body,
                        {"X-ClickCamera": "1", "Cookie": getattr(self, "cookie", ""), **headers})
            response = con.getresponse()
            if response.getheader("Set-Cookie"):
                self.cookie = response.getheader("Set-Cookie").split(";")[0]
            return response.status, response.read()
        finally:
            con.close()

    def test_permissions(self):
        self.assertEqual(self.request("/api/state")[0], 401)
        self.assertEqual(self.request("/api/login", "00000000")[0], 403)
        self.assertEqual(self.request("/api/login", self.code)[0], 200)
        self.assertEqual(self.request("/api/capture", "", Origin="http://other.invalid")[0], 403)
        self.assertEqual(self.request("/api/state", Host="other.invalid")[0], 403)
        self.assertEqual(self.request("/api/logout", "")[0], 200)
        self.assertEqual(self.request("/api/state")[0], 401)

    def test_capture(self):
        self.assertEqual(self.request("/api/login", self.code)[0], 200)
        with self.s.gate:
            self.assertEqual(self.request("/api/capture", "")[0], 409)
        shots = [json.loads(self.request("/api/capture", "")[1]) for _ in range(3)]
        old = "/api/shot/"+shots[0]["id"]+"/"
        new = "/api/shot/"+shots[-1]["id"]+"/"
        self.assertEqual(self.request(old+"image.jpg")[0], 404)
        self.assertEqual(self.request(new+"preview.jpg")[1], b"small")
        encoded = self.request(new+"depth.png")[1]
        png = cv2.imdecode(np.frombuffer(encoded, np.uint8), cv2.IMREAD_UNCHANGED)
        self.assertEqual(png.dtype, np.uint16)
        np.testing.assert_array_equal(png, np.arange(12).reshape(3, 4)+990)
        self.assertEqual(self.request("/api/clear", "")[0], 200)
        self.assertEqual(self.request(new+"depth.bin")[0], 404)

    def test_configuration(self):
        opts = config()
        validate(opts)
        opts["camera"].update(width=1280, height=720)
        with self.assertRaises(ValueError):
            validate(opts)
        opts["camera"]["mode"] = "mono"
        validate(opts)
        opts["server"]["network"] = "0.0.0.0/0"
        with self.assertRaises(ValueError):
            validate(opts)


if __name__ == "__main__":
    unittest.main()
