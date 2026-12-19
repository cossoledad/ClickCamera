"""Offline tests. No camera, SSH, model or board is needed."""
import gzip
import json
import os
import base64
import auth
import threading
import tempfile
import tomllib
import unittest
import io
import time
import zipfile
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

import server
from live import Preview
from engine import validate, formats, default_format, select_format, CALIBRATION


ROOT = Path(__file__).parent


def config():
    return tomllib.loads((ROOT / "config.toml").read_text(encoding="utf8"))


def fake_shot(fmt):
    z = np.arange(12, dtype="<u2").reshape(3, 4) + 990
    meta = dict(kind="metric", width=4, height=3, total=10, engine="test")
    return meta, b"test", gzip.compress(z.tobytes()), b"small"


class StationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        opts = config()
        opts["server"].update(network="127.0.0.0/8", history=2)
        # Exercise the request handler in isolation from TLS and system PAM.
        pam = patch("auth.check_password", side_effect=lambda password: password == b"test-only")
        pam.start()
        cls.addClassCleanup(pam.stop)
        with (patch.object(server, "Engine") as engine, patch.object(server.Station, "server_bind", cls.bind)):
            engine.return_value.cam = opts["camera"]
            old = Path.cwd()
            try:
                os.chdir(ROOT)
                temp = tempfile.TemporaryDirectory()
                cls.addClassCleanup(temp.cleanup)
                cls.s = server.Station(opts, None, temp.name)
                cls.s.finish_request = lambda conn, client: server.Handler(conn, client, cls.s)
            finally:
                os.chdir(old)
            engine.return_value.cam["device"] = str(ROOT)
            engine.return_value.stereo = True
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

    def login(self):
        self.authorization = "Basic "+base64.b64encode(b"radxa:test-only").decode()

    def request(self, url, body=None, **headers):
        con = HTTPConnection(*self.s.server_address, timeout=5)
        try:
            con.request("GET" if body is None else "POST", url, body,
                        {"X-ClickCamera": "1", "Authorization": getattr(self, "authorization", ""), **headers})
            response = con.getresponse()
            self.challenge = response.getheader("WWW-Authenticate")
            return response.status, response.read()
        finally:
            con.close()

    def test_permissions(self):
        for url in ["/", "/debug", "/app.js", "/api/state", "/api/shot/abc", "/board.pdf"]:
            self.assertEqual(self.request(url, Cookie="cc_device=old")[0], 401)
            self.assertTrue(self.challenge.startswith('Basic realm="ClickCamera"'))
        for header in ["Basic *", "Basic "+base64.b64encode(b"radxa:wrong").decode(),
                       "Basic "+base64.b64encode(b"root:test-only").decode()]:
            self.assertEqual(self.request("/", Authorization=header)[0], 401)
        self.assertEqual(self.request("/api/login", "00000000")[0], 401)
        self.login()
        self.assertEqual(self.request("/")[0], 200)
        self.assertEqual(self.request("/api/capture", "", Origin="http://other.invalid")[0], 403)
        self.assertEqual(self.request("/api/state", Host="other.invalid")[0], 403)
        self.assertEqual(self.request("/api/login", "")[0], 404)
        self.assertEqual(self.request("/api/logout", "")[0], 404)

    def test_pam_cache(self):
        account = auth.Account()
        self.login()
        with patch("auth.check_password", return_value=True) as check:
            self.assertEqual(account.authorize(self.authorization), 200)
            self.assertEqual(account.authorize(self.authorization), 200)
            check.assert_called_once()
            self.assertEqual(account.authorize(None), 401)
            account.expires = 0
            check.side_effect = OSError()
            self.assertEqual(account.authorize(self.authorization), 503)
            check.side_effect = None
            check.return_value = False
            for _ in range(6):
                self.assertEqual(account.authorize(self.authorization), 401)
            self.assertEqual(account.authorize(self.authorization), 429)

    def test_capture(self):
        self.login()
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

    def test_history_limit(self):
        self.login()
        with patch.object(self.s, "limit", 20):
            ids = [json.loads(self.request("/api/capture", "")[1])["id"] for _ in range(21)]
            state = json.loads(self.request("/api/state")[1])
            self.assertEqual([m["id"] for m in state["shots"]], ids[:0:-1])
            self.request("/api/clear", "")

    def test_live_permissions(self):
        self.assertEqual(self.request("/api/live/offer", "{}")[0], 401)
        self.assertEqual(self.request("/api/live/frame", "{}")[0], 401)
        self.login()
        self.assertEqual(self.request("/api/live/offer", "[]")[0], 400)
        self.assertEqual(self.request("/api/live/frame", "{}", Origin="http://other.invalid")[0], 403)
        self.assertFalse(self.s.monitor.preview.running)

    def test_formats(self):
        cam = config()["camera"]
        self.assertEqual(default_format(cam).key, "3840x1080")
        stereo = [f for f in formats(cam) if f.stereo]
        self.assertEqual([f.view for f in stereo], [(1920,1080), (1080,1080), (1520,1520),
                                                      (1920,1520), (1280,720), (640,480)])
        self.assertEqual([f.view for f in formats(cam) if not f.stereo],
                         [(1920,1080), (1280,720), (1280,712), (1920,1072), (640,480), (640,472)])
        fit = json.loads((ROOT/"fit.json").read_text())
        f0, x0, y0 = CALIBRATION.intrinsics(fit)
        for fmt in stereo:
            f, x, y = fmt.intrinsics(fit)
            np.testing.assert_allclose([(300-x)/f, (200-y)/f],
                [(300*fmt.scale+fmt.dx-x0)/f0, (200*fmt.scale+fmt.dy-y0)/f0])
        mono = dict(cam, mode="mono", width=800, height=600)
        self.assertEqual([f.key for f in formats(mono)], ["800x600"])
        with self.assertRaises(ValueError):
            select_format(mono, "3840x1080")

    def test_format_switch(self):
        self.assertEqual(self.request("/api/live/format", "{}")[0], 401)
        self.login()
        initial = self.s.monitor.preview.fmt
        self.addCleanup(self.s.monitor.preview.select, initial)
        for url in ("/api/capture", "/api/live/format"):
            self.assertEqual(self.request(url, '{"format":"9999x1"}')[0], 400)
        for fmt in formats(self.s.engine.cam):
            body = json.dumps({"format": fmt.key})
            self.assertEqual(self.request("/api/live/format", body)[0], 200)
            self.assertEqual(self.s.monitor.preview.fmt, fmt)
            self.assertFalse(self.s.monitor.preview.running)
            self.assertEqual(self.request("/api/capture", body)[0], 200)
            self.s.engine.shoot.assert_called_with(fmt)
        self.assertEqual(self.request("/api/capture", "")[0], 200)
        self.s.engine.shoot.assert_called_with(initial)
        self.assertNotEqual(self.s.monitor.preview.fmt, initial)
        self.request("/api/clear", "")

    def test_preview_demand(self):
        preview = Preview(self.s)
        def stream():
            with preview.cv:
                preview.latest = (time.monotonic(), b"one")
                preview.cv.notify_all()
                preview.cv.wait_for(lambda: time.monotonic() >= preview.until, 1)
        with patch.object(preview, "_stream", side_effect=stream) as mock:
            self.assertFalse(preview.running)
            self.assertIs(preview.read(0, True), preview.read(0, False))
            with preview.cv:
                self.assertTrue(preview.cv.wait_for(lambda: not preview.running, 2))
            mock.assert_called_once()
            self.assertFalse(self.s.device.locked())

    def test_calibration(self):
        base = "/api/calibration"
        self.assertEqual(self.request(base)[0], 401)
        self.assertEqual(self.request(base+"/start", "{}")[0], 401)
        self.login()
        self.assertTrue(self.request("/board.pdf")[1].startswith(b"%PDF"))
        def post(op, **args):
            return self.request(base+"/"+op, json.dumps(args))
        self.assertEqual(post("start", interval=199, count=1, delay=0)[0], 400)
        with patch("recording.Stream") as stream:
            cam = stream.return_value.__enter__.return_value
            release = threading.Event()
            seq = iter(range(10))
            def read_frame():
                release.wait(3)
                i = next(seq)
                return i, 123+i*66667, b"untouched"
            cam.next.side_effect = read_frame
            cam.inspect.return_value = (b"thumb", np.ones((2, 4, 2)))
            status, raw = post("start", interval=200, count=2, delay=0, distance=1600)
            self.assertEqual(status, 200)
            sid = json.loads(raw)["id"]
            self.assertEqual(self.request("/api/capture", "")[0], 409)
            release.set()
            for _ in range(100):
                if not self.s.recorder.active:
                    break
                time.sleep(.02)
        path = base+"/"+sid+"/"
        self.assertEqual(self.request(path+"0001-small.jpg")[1], b"thumb")
        self.assertEqual(post("delete", id=sid, frames=["../x"])[0], 400)
        self.assertEqual(post("delete", id=sid, frames=["0001"])[0], 200)
        with zipfile.ZipFile(io.BytesIO(self.request(path+"export.zip")[1])) as z:
            self.assertEqual(z.namelist(), ["session.json", "0002.jpg"])
            self.assertEqual(z.read("0002.jpg"), b"untouched")
            saved = json.loads(z.read("session.json"))
            self.assertEqual(saved["distance"], 1600)
            self.assertEqual(saved["frames"][0]["status"], "similar")
        rec = server.Recorder(self.s.recorder.root, self.s)
        self.assertEqual(rec.state()["run"], saved)

    def test_configuration(self):
        opts = config()
        validate(opts)
        self.assertEqual(opts["server"]["port"], 30129)
        self.assertEqual(opts["server"]["history"], 20)
        with patch.dict(opts["server"], history=21), self.assertRaises(ValueError):
            validate(opts)
        with patch.dict(opts["camera"], live_fps=0), self.assertRaises(ValueError):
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
