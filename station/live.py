"""Demand-driven preview. A single UVC reader publishes only the newest frame."""
import asyncio
import ctypes as c
from fractions import Fraction
import ipaddress
import logging
import secrets
import threading
import time

import numpy as np
from engine import default_format
from recording import Stream

try:
    import av
    from aiortc import RTCPeerConnection, RTCConfiguration, RTCSessionDescription, VideoStreamTrack
    from aiortc.mediastreams import MediaStreamError
except ImportError:
    RTCPeerConnection = None


class Preview:
    def __init__(self, station):
        self.station = station
        self.cv = threading.Condition()
        self.running = False
        self.fmt = default_format(station.engine.cam)
        self.latest = None
        self.original = None
        self.until = 0
        self.full_until = 0
        self.decode_until = 0
        self.original_until = 0

    def select(self, fmt):
        # Switching the shared source does not start an idle camera.
        with self.cv:
            if self.fmt != fmt:
                self.fmt = fmt
                self.latest = self.original = None
                self.cv.notify_all()

    def read(self, after, full, raw=False):
        """Slow consumers skip frames. No queue can accumulate behind an encoder."""
        deadline = time.monotonic() + 4
        with self.cv:
            while True:
                now = time.monotonic()
                if now >= deadline:
                    raise TimeoutError("No camera frame")
                self.until = now + .8
                if raw:
                    self.original_until = self.until
                else:
                    self.decode_until = self.until
                if full:
                    self.full_until = self.until
                if not self.running:
                    self.running = True
                    threading.Thread(target=self._produce, daemon=True, name="preview").start()
                frame = self.original if raw else self.latest
                if frame and frame[0] > after and now - frame[0] < .25:
                    return frame
                self.cv.wait(.25)

    def _produce(self):
        station = self.station
        try:
            while time.monotonic() < self.until:
                # Snapshot and calibration take priority. Never share the UVC
                # handle or engine.buf with either operation.
                if station.gate.locked() or not station.device.acquire(timeout=.1):
                    time.sleep(.04)
                    continue
                try:
                    if not station.gate.locked():
                        self._stream()
                finally:
                    station.device.release()
        except Exception:
            logging.exception("Live preview failed")
            time.sleep(.5)
        finally:
            with self.cv:
                self.running = False
                self.latest = self.original = None
                self.cv.notify_all()

    def _stream(self):
        e = self.station.engine
        cam = e.cam
        fps = cam.get("live_fps", 30 if e.stereo else cam["fps"])
        fmt = self.fmt
        scale = min(.5, 640/max(fmt.view))
        w, h = (max(2, round(dim * scale / 2)*2) for dim in fmt.view)
        decode = e.lib.live_bgr
        decode.argtypes = [c.c_void_p, c.c_int, c.c_int, c.c_void_p, c.c_int, c.c_int]
        with Stream(e, fps, fmt) as stream:
            last = 0
            while self.fmt == fmt and not self.station.gate.locked() and time.monotonic() < self.until:
                _, _, jpg = stream.next()
                stamp = time.monotonic()
                if not jpg:
                    continue
                if stamp < self.original_until:
                    with self.cv:
                        if self.fmt != fmt:
                            break
                        self.original = stamp, bytes(jpg)
                        self.cv.notify_all()
                if stamp > self.decode_until or (stamp > self.full_until and stamp-last < .075):
                    continue
                image = np.empty((h, w, 3), np.uint8)
                if decode(e.buf.ctypes.data, len(jpg), int(fmt.stereo), image.ctypes.data, w, h):
                    continue
                last = stamp
                with self.cv:
                    if self.fmt != fmt:
                        break
                    self.latest = stamp, image
                    self.cv.notify_all()

    def jpeg(self, raw=False):
        # HTTP fallback is client paced, with one outstanding request per viewer.
        _, image = self.read(time.monotonic(), False, raw)
        if raw:
            return image
        buf = np.empty(512*1024, np.uint8)
        encode = self.station.engine.lib.live_jpeg
        encode.argtypes = [c.c_void_p, c.c_int, c.c_int, c.c_void_p, c.c_int]
        n = encode(image.ctypes.data, image.shape[1], image.shape[0], buf.ctypes.data, buf.size)
        if n <= 0:
            raise ValueError("Preview encoding failed")
        return buf[:n].tobytes()


if RTCPeerConnection:
    class CameraTrack(VideoStreamTrack):
        def __init__(self, preview):
            super().__init__()
            self.preview = preview
            self.start = self.last = time.monotonic()
            self.low = False

        async def recv(self):
            while self.readyState == "live":
                try:
                    # Pace by camera timestamps even alongside a full-rate peer.
                    after = self.last + (.075 if self.low else 0)
                    stamp, image = await asyncio.to_thread(self.preview.read, after, not self.low)
                except TimeoutError:
                    continue
                self.last = stamp
                frame = av.VideoFrame.from_ndarray(image, format="bgr24")
                factor = 2 if self.low else 1
                frame = frame.reformat(width=frame.width//factor//2*2,
                                       height=frame.height//factor//2*2, format="yuv420p")
                frame.pts = int((stamp-self.start)*90000)
                frame.time_base = Fraction(1, 90000)
                return frame
            raise MediaStreamError


class Monitor:
    def __init__(self, station):
        self.preview = Preview(station)
        self.peers = {}
        self.loop = None
        if RTCPeerConnection:
            self.loop = asyncio.new_event_loop()
            threading.Thread(target=self.loop.run_forever, daemon=True, name="rtc").start()

    def command(self, op, data):
        if not self.loop:
            raise RuntimeError("WebRTC unavailable")
        task = asyncio.run_coroutine_threadsafe(self._command(op, data), self.loop)
        try:
            return task.result(8)
        except TimeoutError:
            task.cancel()
            raise

    async def _close(self, key):
        item = self.peers.pop(key, None)
        if item:
            pc, track = item[:2]
            track.stop()
            await pc.close()

    async def _expire(self, key):
        while key in self.peers:
            ttl = self.peers[key][2] - time.monotonic()
            if ttl <= 0:
                await self._close(key)
                break
            await asyncio.sleep(ttl)

    async def _command(self, op, data):
        if op != "offer":
            key = data.get("id")
            if op == "stop" and isinstance(key, str) and key not in self.peers:
                return {}
            if not isinstance(key, str) or key not in self.peers:
                raise ValueError("Unknown session")
            if op == "stop":
                await self._close(key)
            elif op == "ping":
                item = self.peers[key]
                item[2] = time.monotonic() + 10
                item[1].low = data.get("low") is True
            else:
                raise ValueError("Unknown operation")
            return {}
        if len(self.peers) >= 4:
            raise RuntimeError("Preview capacity reached")
        sdp = data.get("sdp")
        if not isinstance(sdp, str):
            raise ValueError("Missing offer")
        lines = sdp.splitlines()
        # The browser initiates ICE on the LAN. Do not dial arbitrary addresses
        # supplied in the offer or use any external STUN/TURN server.
        media = [line for line in lines if line.startswith("m=")]
        if len(media) != 1 or not media[0].startswith("m=video ") or "a=recvonly" not in lines:
            raise ValueError("Receive-only video required")
        offer = "\r\n".join(x for x in lines if not x.startswith(("a=candidate:", "a=end-of-candidates"))) + "\r\n"
        key = secrets.token_urlsafe(18)
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        track = CameraTrack(self.preview)
        self.peers[key] = [pc, track, time.monotonic()+12]

        @pc.on("connectionstatechange")
        async def changed():
            if pc.connectionState in ("failed", "closed"):
                await self._close(key)

        try:
            await pc.setRemoteDescription(RTCSessionDescription(sdp=offer, type="offer"))
            pc.addTrack(track)
            await pc.setLocalDescription(await pc.createAnswer())
            asyncio.create_task(self._expire(key))
            # Advertise only the configured LAN, even on a multi-homed board.
            net = self.preview.station.net
            answer = [line for line in pc.localDescription.sdp.splitlines()
                      if not line.startswith("a=candidate:") or
                      ipaddress.ip_address(line.split()[4]) in net]
            return dict(id=key, type="answer", sdp="\r\n".join(answer)+"\r\n")
        except BaseException:
            await self._close(key)
            raise
