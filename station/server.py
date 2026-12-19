"""ClickCamera LAN snapshot server. One capture at a time, bounded RAM history."""
import argparse
import gzip
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import struct
import threading
import time
import tomllib
import zlib
from collections import deque
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
from engine import Engine, validate, formats, default_format, select_format
from recording import Recorder
from live import Monitor


def timed_out():
    logging.error("Capture deadline exceeded. Restarting service.")
    os._exit(1)


def png16(meta, compressed):
    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data +
                struct.pack(">I", zlib.crc32(data, zlib.crc32(tag))))
    w, h = meta["width"], meta["height"]
    pixels = np.frombuffer(gzip.decompress(compressed), "<u2").reshape(h, w)
    lines = np.zeros((h, 1 + w*2), np.uint8)
    lines[:, 1:] = pixels.astype(">u2").view(np.uint8)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 16, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(lines, 1)) + chunk(b"IEND", b""))


class Station(ThreadingHTTPServer):
    request_queue_size = 24

    def __init__(self, config, credentials, calibration_dir):
        validate(config)
        opts = config["server"]
        self.net = ipaddress.IPv4Network(opts["network"])
        self.pin, self.token = credentials.split()
        if not re.fullmatch(r"[0-9]{8}", self.pin) or len(self.token) < 32:
            raise ValueError("Invalid pairing file")
        self.engine = Engine(config)
        self.limit = opts["history"]
        self.photos = {}
        self.gate = threading.Lock()
        self.device = threading.Lock()
        self.monitor = Monitor(self)
        self.recorder = Recorder(calibration_dir, self)
        self.failures = deque()
        self.attempt_lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(20)
        self.ready = False
        self.static = {"/": ("text/html", "index.html"), "/app.js": ("text/javascript", "app.js"),
                       "/debug": ("text/html", "debug.html"), "/debug.js": ("text/javascript", "debug.js"),
                       "/debug.css": ("text/css", "debug.css"), "/board.pdf": ("application/pdf", "board.pdf"),
                       "/monitor.js": ("text/javascript", "monitor.js"),
                       "/camera.svg": ("image/svg+xml", "camera.svg"),
                       "/app.css": ("text/css", "app.css"), "/iris.svg": ("image/svg+xml", "iris.svg")}
        for path, (mime, name) in self.static.items():
            file = Path("web", name)
            if name == "board.pdf" and not file.exists():
                file = Path(__file__).resolve().parent.parent / "output/pdf/ClickCamera-A4.pdf"
            self.static[path] = (mime, file.read_bytes())
        super().__init__(("0.0.0.0", opts["port"]), Handler)

    def service_actions(self):
        if Path(self.engine.cam["device"]).exists():
            self.missing_since = None
        elif not getattr(self, "missing_since", None):
            self.missing_since = time.monotonic()
        elif time.monotonic() - self.missing_since > 3:
            logging.info("Camera removed, exiting cleanly")
            raise SystemExit(0)

    def verify_request(self, request, client):
        ip = ipaddress.IPv4Address(client[0])
        request.settimeout(12)
        return (ip.is_loopback or ip in self.net) and self.slots.acquire(False)

    def process_request_thread(self, *args):
        try:
            super().process_request_thread(*args)
        finally:
            self.slots.release()

    def prepare(self):
        watchdog = threading.Timer(60, timed_out)
        watchdog.start()
        try:
            self.engine.initialize()
            self.ready = True
        except Exception:
            logging.exception("Startup failed")
            os._exit(1)
        finally:
            watchdog.cancel()

    def correct(self, pin):
        with self.attempt_lock:
            now = time.monotonic()
            while self.failures and self.failures[0] < now - 60:
                self.failures.popleft()
            if len(self.failures) >= 10:
                return 429
            if secrets.compare_digest(pin, self.pin.encode()):
                return 200
            self.failures.append(now)
            return 403


class Handler(BaseHTTPRequestHandler):
    server_version = "ClickCamera"
    sys_version = ""

    def log_message(self, *args):
        pass

    def reply(self, status, content, mime="application/json", **headers):
        if not isinstance(content, bytes):
            content = json.dumps(content, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'")
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        try:
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def authenticated(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get("cc_device")
            return cookie and secrets.compare_digest(cookie.value.encode(), self.server.token.encode())
        except CookieError:
            return False

    def valid_host(self):
        host = self.headers.get("Host", "")
        names = {self.connection.getsockname()[0], "localhost", socket.gethostname(), socket.gethostname()+".local"}
        return host in {f"{name}:{self.server.server_port}" for name in names}

    def do_GET(self):
        s = self.server
        if not self.valid_host():
            return self.reply(403, {})
        if self.path in s.static:
            mime, content = s.static[self.path]
            return self.reply(200, content, mime)
        if self.path == "/health":
            return self.reply(200 if s.ready else 503, {"ready": s.ready, "service": "clickcamera"})
        if not self.authenticated():
            return self.reply(401, {})
        if self.path.startswith("/api/calibration"):
            return self.calibration_get()
        if self.path == "/api/state":
            cam = s.engine.cam
            return self.reply(200, dict(name=cam["name"], mode=cam["mode"], model=s.engine.backend,
                online=Path(cam["device"]).exists(), ready=s.ready, busy=s.gate.locked(),
                rtc=bool(s.monitor.loop), live=s.monitor.preview.running,
                formats=[dict(key=f.key, stereo=f.stereo) for f in formats(cam)],
                defaultFormat=default_format(cam).key, liveFormat=s.monitor.preview.fmt.key,
                size=[cam["width"], cam["height"]], limit=s.limit, rotate180=cam.get("rotate180", False),
                shots=[item[0] for item in reversed(list(s.photos.values()))]))
        match = re.fullmatch(r"/api/shot/([0-9a-f]{16})/(image\.jpg|preview\.jpg|depth\.bin|depth\.png)", self.path)
        if match:
            item = s.photos.get(match[1])
            if item:
                m, jpg, depth, preview = item
                if match[2] == "preview.jpg":
                    return self.reply(200, preview, "image/jpeg")
                if match[2] == "image.jpg":
                    return self.reply(200, jpg, "image/jpeg")
                if depth and match[2] == "depth.bin":
                    return self.reply(200, depth, "application/octet-stream", Content_Encoding="gzip")
                if depth:
                    return self.reply(200, png16(m, depth), "image/png")
        return self.reply(404, {})

    def calibration_get(self):
        rec = self.server.recorder
        match = re.fullmatch(r"/api/calibration(?:/(\d{8}-\d{6}-[a-f0-9]{8})(?:/(export\.zip|\d{4}(?:-small)?\.jpg))?)?", self.path)
        if not match:
            return self.reply(404, {})
        sid, name = match.groups()
        if name is None:
            return self.reply(200, rec.state(sid))
        if sid not in rec.sessions:
            return self.reply(404, {})
        if name == "export.zip":
            try:
                return rec.export(sid, self)
            except RuntimeError as exc:
                return self.reply(409, {"error": str(exc)})
        try:
            return self.reply(200, (rec.root/sid/name).read_bytes(), "image/jpeg")
        except FileNotFoundError:
            return self.reply(404, {})

    def calibration_post(self):
        rec = self.server.recorder
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or len(length) > 5 or not 0 < int(length) <= 8192:
            return self.reply(400, {})
        try:
            opts = json.loads(self.rfile.read(int(length)))
            if not isinstance(opts, dict):
                return self.reply(400, {})
            if self.path == "/api/calibration/start":
                return self.reply(200, {"id": rec.start(opts)})
            sid = opts.get("id")
            if not isinstance(sid, str) or sid not in rec.sessions:
                return self.reply(404, {})
            if self.path == "/api/calibration/stop":
                rec.cancel(sid)
            elif self.path == "/api/calibration/delete":
                rec.remove(sid, opts.get("frames"))
            else:
                return self.reply(404, {})
            return self.reply(200, {})
        except ValueError as exc:
            return self.reply(400, {"error": str(exc)})
        except RuntimeError as exc:
            return self.reply(409, {"error": str(exc)})
        except OSError:
            return self.reply(507, {"error": "请检查存储权限，并至少留出 1 GiB 可用空间。"})

    def live_post(self):
        monitor = self.server.monitor
        op = self.path.removeprefix("/api/live/")
        if op not in ("frame", "format", "offer", "stop", "ping"):
            return self.reply(404, {})
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or len(length) > 5 or int(length) > 49152:
            return self.reply(400, {})
        if not self.server.ready:
            return self.reply(503, {})
        try:
            data = json.loads(self.rfile.read(int(length)) or b"{}")
            if not isinstance(data, dict):
                return self.reply(400, {})
            if op == "format":
                fmt = select_format(self.server.engine.cam, data["format"])
                monitor.preview.select(fmt)
                return self.reply(200, {"liveFormat": fmt.key})
            if op == "frame":
                return self.reply(200, monitor.preview.jpeg(data.get("raw") is True), "image/jpeg")
            return self.reply(200, monitor.command(op, data))
        except (ValueError, KeyError, TypeError):
            return self.reply(400, {})
        except (RuntimeError, TimeoutError):
            return self.reply(503, {})
        except Exception:
            logging.exception("Live negotiation failed")
            return self.reply(400, {})

    def do_POST(self):
        s = self.server
        if (not self.valid_host() or self.headers.get("X-ClickCamera") != "1" or
                self.headers.get("Origin", "http://"+self.headers["Host"]) != "http://"+self.headers["Host"]):
            return self.reply(403, {})
        if self.path == "/api/login":
            if self.headers.get("Content-Length") != "8":
                return self.reply(400, {})
            code = s.correct(self.rfile.read(8))
            if code != 200:
                return self.reply(code, {})
            return self.reply(200, {}, Set_Cookie=f"cc_device={s.token}; Path=/; Max-Age=7776000; HttpOnly; SameSite=Strict")
        if not self.authenticated():
            return self.reply(401, {})
        if self.path.startswith("/api/calibration/"):
            return self.calibration_post()
        if self.path.startswith("/api/live/"):
            return self.live_post()
        if self.path == "/api/logout":
            return self.reply(200, {}, Set_Cookie="cc_device=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict")
        if self.path not in ("/api/capture", "/api/clear"):
            return self.reply(404, {})
        if not s.ready or not s.gate.acquire(False):
            return self.reply(409, {})
        try:
            if self.path == "/api/clear":
                s.photos.clear()
                return self.reply(200, {})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 <= length <= 256:
                    raise ValueError()
                data = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(data, dict):
                    raise ValueError()
                fmt = select_format(s.engine.cam, data.get("format"))
            except ValueError:
                return self.reply(400, {})
            watchdog = threading.Timer(35, timed_out)
            watchdog.start()
            try:
                with s.device:
                    meta, photo, depth, preview = s.engine.shoot(fmt)
            except Exception:
                logging.exception("Capture failed")
                return self.reply(503, {})
            finally:
                watchdog.cancel()
            key = meta["id"] = secrets.token_hex(8)
            if len(s.photos) >= s.limit:
                s.photos.pop(next(iter(s.photos)))
            s.photos[key] = (meta, photo, depth, preview)
            logging.info("Capture: %s, %s, %s ms", meta["kind"], meta["engine"], meta["total"])
        finally:
            s.gate.release()
        return self.reply(200, meta)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    settings = tomllib.loads(args.config.read_text())
    if args.check:
        validate(settings)
        Engine(settings)
        for filename in ("index.html", "app.js", "app.css", "iris.svg", "monitor.js", "camera.svg",
                         "debug.html", "debug.js", "debug.css", "board.pdf"):
            if not Path("web", filename).stat().st_size:
                raise ValueError(filename)
    else:
        # Type=simple leaves boot independent of camera enumeration.
        for _ in range(16):
            if Path(settings["camera"]["device"]).exists():
                break
            time.sleep(.5)
        else:
            logging.info("Camera absent, exiting cleanly")
            raise SystemExit(0)
        with Station(settings, args.key.read_text(), args.config.resolve().parent / "calibration") as station:
            threading.Thread(target=station.prepare, daemon=True).start()
            station.serve_forever()
