"""Bounded V4L2 bursts, persistent paired originals, and advisory preview checks."""
import ctypes as c
import json
import logging
import os
import secrets
import shutil
import threading
import time
import zipfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from engine import CALIBRATION


def atomic(path, data):
    temp = path.with_suffix(path.suffix + ".part")
    temp.write_bytes(data)
    os.replace(temp, path)


class Stream:
    def __init__(self, engine, fps=None, fmt=CALIBRATION):
        self.engine = engine
        self.fps = fps
        self.fmt = fmt
        lib = self.lib = engine.lib
        lib.burst_open.argtypes = [c.c_char_p, c.c_int, c.c_int, c.c_int]
        lib.burst_open.restype = c.c_void_p
        lib.burst_close.argtypes = [c.c_void_p]
        lib.burst_close.restype = None
        lib.burst_next.argtypes = [c.c_void_p, c.c_void_p, c.c_uint, c.POINTER(c.c_uint), c.POINTER(c.c_longlong)]
        lib.inspect_pair.argtypes = [c.c_char_p, c.c_int, c.c_void_p, c.c_int, c.c_void_p]
        self.preview = np.empty(512*1024, np.uint8)

    def __enter__(self):
        cam = self.engine.cam
        self.handle = self.lib.burst_open(cam["device"].encode(), self.fps or cam["fps"],
                                          self.fmt.width, self.fmt.height)
        if not self.handle:
            raise OSError("Cannot open camera")
        return self

    def __exit__(self, *exc):
        self.lib.burst_close(self.handle)

    def next(self):
        seq, stamp = c.c_uint(), c.c_longlong()
        buf = self.engine.buf
        n = self.lib.burst_next(self.handle, buf.ctypes.data, buf.size, c.byref(seq), c.byref(stamp))
        if n < 0:
            raise OSError("Camera stream failed")
        return seq.value, stamp.value, memoryview(buf)[:n]

    def inspect(self, jpg):
        corners = np.zeros((2, 4, 2), np.float32)
        n = self.lib.inspect_pair(jpg, len(jpg), self.preview.ctypes.data, self.preview.size,
                                  corners.ctypes.data)
        if n <= 0:
            raise ValueError("Bad preview")
        return self.preview[:n].tobytes(), corners


class Recorder:
    def __init__(self, root, station):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.station = station
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.sessions = {}
        self.active = None
        self.exports = set()
        for path in sorted(self.root.glob("*/session.json")):
            try:
                run = json.loads(path.read_bytes())
                if run["id"] != path.parent.name:
                    continue
                if run["phase"] in ("waiting", "recording", "finishing"):
                    run["phase"] = "interrupted"
                # Recover originals written just before a power loss.
                folder = path.parent
                frames = {f["id"]: f for f in run["frames"]}
                run["frames"] = [frames.get(p.stem, dict(id=p.stem, status="unknown"))
                                 for p in sorted(folder.glob("[0-9][0-9][0-9][0-9].jpg"))]
                for frame in run["frames"]:
                    if frame["status"] == "pending":
                        frame["status"] = "unknown"
                if run["frames"]:
                    self.sessions[run["id"]] = run
            except (ValueError, KeyError, OSError):
                logging.exception("Unreadable session %s", path)

    def save(self, run):
        atomic(self.root/run["id"]/"session.json", json.dumps(run, ensure_ascii=False).encode())

    def state(self, sid=None):
        free = shutil.disk_usage(self.root).free//(1024**2)
        with self.lock:
            runs = [r for r in reversed(self.sessions.values()) if r["frames"] or
                    r["id"] == self.active or r["phase"] == "failed"]
            run = self.sessions.get(sid) if sid else (runs[0] if runs else None)
            listing = [dict(id=r["id"], date=r["date"], count=len(r["frames"])) for r in runs]
            return dict(active=self.active, sessions=listing, run=json.loads(json.dumps(run)),
                        free=free,
                        stereo=self.station.engine.stereo, rotate180=self.station.engine.cam.get("rotate180", False))

    def start(self, opts):
        interval, count, delay = (opts.get(k) for k in ("interval", "count", "delay"))
        distance = opts.get("distance")
        if (type(interval) is not int or not 200 <= interval <= 5000 or
                type(count) is not int or not 1 <= count <= 300 or
                type(delay) is not int or not 0 <= delay <= 30 or
                interval*(count-1) > 300000 or
                (distance is not None and (type(distance) is not int or not 300 <= distance <= 10000))):
            raise ValueError("请检查采集参数，单次时长不超过 5 分钟。")
        s = self.station
        if not s.engine.stereo:
            raise ValueError("当前需要 3040 × 1520 双目模式。")
        if not s.ready or not s.gate.acquire(False):
            raise RuntimeError("相机正忙，请稍后再试。")
        try:
            with self.lock:
                self.check_space()
                sid = time.strftime("%Y%m%d-%H%M%S-")+secrets.token_hex(4)
                (self.root/sid).mkdir(mode=0o700)
                run = dict(id=sid, date=time.strftime("%Y-%m-%d %H:%M:%S"), phase="waiting",
                           interval=interval, count=count, delay=delay, distance=distance,
                           size=[3040, 1520], pattern=[6, 9], square_mm=25, frames=[],
                           remaining=delay, error="", fps=s.engine.cam["fps"])
                self.save(run)
                self.sessions[sid] = run
                self.active = sid
                self.stop.clear()
                threading.Thread(target=self.record, args=(run,), daemon=True).start()
                return sid
        except Exception:
            self.active = None
            s.gate.release()
            raise

    def check_space(self):
        if shutil.disk_usage(self.root).free < 1024**3:
            raise OSError("Low disk space")

    def cancel(self, sid):
        with self.lock:
            if self.active != sid or not sid:
                raise RuntimeError("该批次已停止。")
            self.stop.set()

    def store_frame(self, stream, run, frame, seen, jpg):
        folder = self.root/run["id"]
        self.check_space()
        atomic(folder/(frame["id"]+".jpg"), jpg)
        with self.lock:
            run["frames"].append(frame)
        # Only this worker writes the active run. Checkpoint periodically,
        # without holding the API lock during potentially slow SD card I/O.
        if len(run["frames"]) % 10 == 0:
            self.save(run)
        try:
            preview, corners = stream.inspect(jpg)
            atomic(folder/(frame["id"]+"-small.jpg"), preview)
            eyes = np.any(corners, axis=(1, 2)).tolist()
            status = "both" if all(eyes) else "one" if any(eyes) else "none"
            if status == "both":
                # Match outlines regardless of the detector's starting corner.
                p = corners[0]
                if any(min(np.linalg.norm(p-q, axis=1).mean(),
                           np.linalg.norm(p-np.roll(q, 2, axis=0), axis=1).mean()) < 6 for q in seen):
                    status = "similar"
                else:
                    seen.append(p.copy())
            with self.lock:
                frame.update(status=status, eyes=eyes, preview=True)
        except Exception:
            logging.exception("Preview check failed")
            with self.lock:
                frame["status"] = "unknown"

    def record(self, run):
        phase = "done"
        try:
            for seconds in range(run["delay"], 0, -1):
                with self.lock:
                    run["remaining"] = seconds
                if self.stop.wait(1):
                    break
            if not self.stop.is_set():
                with self.lock:
                    run.update(phase="recording", remaining=0)
                with ThreadPoolExecutor(1) as worker:
                    with self.station.device, Stream(self.station.engine) as stream:
                        pending = self.collect(run, stream, worker)
                    with self.lock:
                        run["phase"] = "finishing"
                    for task in pending:
                        task.result()
            if self.stop.is_set():
                phase = "stopped"
        except Exception:
            logging.exception("Burst failed")
            phase = "failed"
            with self.lock:
                run["error"] = "采集中断，请检查相机和剩余空间。已保存的原图仍可使用。"
        finally:
            with self.lock:
                run["phase"] = phase
                try:
                    self.save(run)
                finally:
                    self.active = None
                    self.station.gate.release()

    def collect(self, run, stream, worker):
        start = None
        seen = []
        pending = deque()
        buffered = 0
        submitted = 0
        warm = self.station.engine.cam["warmup"]
        period = run["interval"] / 1000
        deadline = time.monotonic() + period*run["count"] + 15
        half = min(.04, .5 / run["fps"])
        while not self.stop.is_set() and submitted < run["count"]:
            while pending and (pending[0][0].done() or buffered >= 96 << 20):
                task, n = pending.popleft()
                task.result()
                buffered -= n
            seq, stamp, data = stream.next()
            # Kernel timestamps reflect exposure cadence even if the host stalls.
            now = stamp / 1e6 if stamp else time.monotonic()
            if self.stop.is_set():
                break
            if time.monotonic() > deadline:
                raise TimeoutError("Capture deadline")
            if not data:
                continue
            if warm:
                warm -= 1
                continue
            if start is None:
                start = due = now
            if now < due - half:
                continue
            # Skip missed deadlines instead of writing a rapid burst of stale frames.
            due = max(due + period, now + period - half)
            submitted += 1
            fid = f'{submitted:04d}'
            frame = dict(id=fid, status="pending", sequence=seq, timestamp_us=stamp,
                         elapsed_ms=round((now-start)*1000, 2), time_ms=time.time_ns()//1000000)
            # The next dequeue reuses engine.buf. Keep only a bounded queue of copies.
            task = worker.submit(self.store_frame, stream, run, frame, seen, bytes(data))
            pending.append((task, len(data)))
            buffered += len(data)
        return [task for task, _ in pending]

    def remove(self, sid, ids):
        with self.lock:
            if self.active == sid or sid in self.exports:
                raise RuntimeError("采集或导出期间不能删除。")
            run = self.sessions[sid]
            known = {f["id"] for f in run["frames"]}
            if not isinstance(ids, list) or not ids or any(not isinstance(k,str) or k not in known for k in ids):
                raise ValueError("请重新选择照片。")
            for key in set(ids):
                for suffix in (".jpg", "-small.jpg"):
                    (self.root/sid/(key+suffix)).unlink(missing_ok=True)
            run["frames"] = [f for f in run["frames"] if f["id"] not in ids]
            self.save(run)

    def export(self, sid, handler):
        with self.lock:
            if sid == self.active or self.exports:
                raise RuntimeError("请等待采集或导出结束。")
            run = self.sessions[sid]
            self.exports.add(sid)
        try:
            handler.send_response(200)
            handler.send_header("Content-Type", "application/zip")
            handler.send_header("Cache-Control", "no-store")
            handler.send_header("Content-Disposition", f'attachment; filename="ClickCamera-{sid}.zip"')
            handler.end_headers()
            with zipfile.ZipFile(handler.wfile, "w", compression=zipfile.ZIP_STORED) as archive:
                archive.writestr("session.json", json.dumps(run, indent=2, ensure_ascii=False))
                for frame in run["frames"]:
                    name = frame["id"]+".jpg"
                    archive.write(self.root/sid/name, name)
        except OSError:
            logging.warning("Download interrupted")
        finally:
            with self.lock:
                self.exports.remove(sid)
