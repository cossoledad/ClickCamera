"""Single-owner capture and inference. Asset paths are relative to the release."""
import ctypes as c
import gzip
import ipaddress
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np


def elapsed(t):
    return round((time.perf_counter() - t) * 1000, 1)


def validate(config):
    cam, srv = config["camera"], config["server"]
    network = ipaddress.IPv4Network(srv["network"])
    if not any(network.subnet_of(ipaddress.IPv4Network(block)) for block in
               ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")):
        raise ValueError("Choose a private LAN subnet")
    if cam["mode"] not in ("stereo", "mono") or config["depth"]["engine"] not in ("auto", "cpu", "off"):
        raise ValueError("Invalid camera.mode or depth.engine")
    for key, low, high in (("width", 32, 4096), ("height", 32, 3072), ("fps", 1, 60), ("warmup", 0, 60)):
        if type(cam[key]) is not int or not low <= cam[key] <= high:
            raise ValueError(f"Invalid {key}")
    if cam["mode"] == "stereo" and (cam["width"], cam["height"]) != (3040, 1520):
        raise ValueError("This stereo profile requires 3040 x 1520")
    if type(cam.get("live_fps", 30)) is not int or not 1 <= cam.get("live_fps", 30) <= 60:
        raise ValueError("Invalid live_fps")
    if type(cam.get("rotate180", False)) is not bool:
        raise ValueError("rotate180 must be a boolean")
    if not cam["device"].startswith("/dev/") or not cam["name"].strip():
        raise ValueError("Invalid camera device or name")
    if (type(srv["history"]) is not int or type(srv["port"]) is not int or
            not 1 <= srv["history"] <= 20 or not 1024 <= srv["port"] <= 65535):
        raise ValueError("Invalid history or port")


class CPU:
    def __init__(self):
        import onnxruntime as ort
        opt = ort.SessionOptions()
        opt.intra_op_num_threads = 4
        opt.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.model = ort.InferenceSession("depth-anything-v2-small.onnx", opt, providers=["CPUExecutionProvider"])

    def encode(self, rgb):
        data = (rgb - np.float32([.485, .456, .406])) / np.float32([.229, .224, .225])
        return np.ascontiguousarray(data.transpose(2, 0, 1)[None])

    def run(self, x):
        return self.model.run(None, {"pixel_values": x})[0]

    def decode(self, y):
        return y


class Engine:
    def __init__(self, config):
        self.cam = config["camera"]
        self.stereo = self.cam["mode"] == "stereo"
        self.width = self.cam["width"] // (2 if self.stereo else 1)
        self.height = self.cam["height"]
        self.mode = config["depth"]["engine"]
        self.backend = "off"
        self.lib = lib = c.CDLL("./camera.so")
        u8, fp, u16 = [np.ctypeslib.ndpointer(dtype=t, flags="C_CONTIGUOUS")
                       for t in (np.uint8, np.float32, np.uint16)]
        lib.snap.argtypes = [c.c_char_p, c.c_int, c.c_int, c.c_int, c.c_int,
                             u8, c.c_uint, c.POINTER(c.c_longlong)]
        lib.load_frame.argtypes = [u8, c.c_int, c.c_int, c.c_int, c.c_int]
        lib.resize_left.argtypes = [fp]
        lib.stereo_frame.argtypes = [c.c_int]
        lib.fusion_frame.argtypes = [fp, c.c_int, fp]
        lib.relative_map.argtypes = [fp, c.c_int, u16, c.c_int, c.c_int]
        lib.thumbnail.argtypes = [fp, u8, c.c_int]
        self.buf = np.empty(24 << 20, np.uint8)
        self.rgb = np.empty((518, 518, 3), np.float32)
        self.thumb = np.empty(128 << 10, np.uint8)
        self.z = np.empty((self.height, self.width), np.float32)
        self.values = np.empty(self.z.shape, '<u2')
        self.worker = ThreadPoolExecutor(1, thread_name_prefix="stereo")
        if self.stereo:
            fit = json.loads(Path("fit.json").read_text())
            self.intrinsics = [fit["focal_left_and_right_minus_left_px"][0], *fit["principal_left_xy_px"]]

    def initialize(self):
        if self.mode == "off":
            return
        if self.mode == "auto":
            try:
                from qnn import Htp
                self.model = Htp(cache=True, profile=False)
                self.backend = "HTP"
                return
            except Exception:
                logging.exception("HTP unavailable, trying CPU")
        try:
            self.model = CPU()
            self.backend = "CPU"
        except Exception:
            logging.exception("Inference unavailable, photo only")
            self.backend = "off"

    def shoot(self):
        start = time.perf_counter()
        cam, stamp = self.cam, c.c_longlong()
        n = self.lib.snap(cam["device"].encode(), cam["width"], self.height, cam["fps"],
                          cam["warmup"], self.buf, self.buf.size, c.byref(stamp))
        if n < 1:
            raise OSError("Camera unavailable")
        capture = elapsed(start)
        if self.lib.load_frame(self.buf, n, cam["width"], self.height, self.stereo):
            raise OSError("Invalid MJPEG frame")
        meta = dict(time=stamp.value, width=self.width, height=self.height, stereo=self.stereo,
                    kind="photo", capture=capture, decode=round(elapsed(start)-capture, 1),
                    engine=self.backend, points=0, compute=0)
        photo = self.buf[:n].tobytes()
        meta["local"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stamp.value / 1000))
        if self.lib.resize_left(self.rgb):
            raise OSError("Image preprocessing failed")
        size = self.lib.thumbnail(self.rgb, self.thumb, self.thumb.size)
        preview = self.thumb[:size].tobytes() if size > 0 else photo
        depth = None
        if self.backend != "off":
            try:
                depth = self.measure(meta)
            except Exception:
                logging.exception("Depth failed, keeping original")
                meta["kind"] = "photo"
                if self.backend == "HTP":
                    self.mode = "cpu"
                    self.initialize()
        meta["total"] = elapsed(start)
        return meta, photo, depth, preview

    def measure(self, meta):
        start = time.perf_counter()
        lib = self.lib
        stereo = self.worker.submit(lib.stereo_frame, 0) if self.stereo else None
        try:
            y = self.model.decode(self.model.run(self.model.encode(self.rgb)))
            pred = np.ascontiguousarray(y.squeeze(), np.float32)
            if pred.shape != (518, 518) or not np.isfinite(pred).all():
                raise RuntimeError("Unexpected model output")
        finally:
            # Do not allow another capture to replace the image while Vulkan reads it.
            matched = stereo is not None and stereo.result() == 0
        if (matched and lib.fusion_frame(pred, 518, self.z) == 0 and
                np.isfinite(self.z).all() and self.z.min() > 0 and self.z.max() < 65.535):
            meta.update(kind="metric", points=lib.accepted_count(), intrinsics=self.intrinsics)
            np.rint(self.z * 1000, out=self.z)
            np.copyto(self.values, self.z, casting="unsafe")
        elif not lib.relative_map(pred, 518, self.values, self.width, self.height):
            meta["kind"] = "relative"
        else:
            return None
        meta["compute"] = elapsed(start)
        lo, hi = np.percentile(self.values[::4, ::4], [.1, 99.9])
        meta.update(low=int(lo), high=max(int(lo)+1, int(hi)))
        return gzip.compress(memoryview(self.values).cast("B"), compresslevel=1)
