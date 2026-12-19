"""Compare paired-frame Z from the original CPU model and QNN, sharing stereo anchors."""
import argparse
import ctypes as c
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter

import numpy as np
import onnxruntime as ort
from qnn import Htp

parser = argparse.ArgumentParser()
parser.add_argument("photos", type=Path, nargs="+")
parser.add_argument("--runs", type=int, default=3)
parser.add_argument("--output", type=Path)
parser.add_argument("--cache", action="store_true")
parser.add_argument("--compare", action="store_true", help="Also run original CPU model outside the timed loop")
mode = parser.add_mutually_exclusive_group()
mode.add_argument("--grid", type=int, choices=[760, 380, 256], default=760)
mode.add_argument("--sparse", action="store_true", help="Adreno Vulkan sparse stereo")
args = parser.parse_args()
if args.runs < 1:
    parser.error("--runs must be positive")
lib = c.CDLL("./probe.so")
buf = np.ctypeslib.ndpointer(dtype=np.float32, flags="C_CONTIGUOUS")
lib.resize_left.argtypes = [buf]
lib.fusion_frame.argtypes = [buf, c.c_int, buf]
lib.read_pair.argtypes = [c.c_char_p]
lib.stereo_frame.argtypes = [c.c_int]
lib.gpu_ms.restype = c.c_double


def call(fn, *args):
    start = perf_counter()
    if fn(*args):
        raise RuntimeError(fn.__name__)
    return (perf_counter() - start) * 1000


def fuse(depth):
    z = np.empty((1520, 1520), np.float32)
    duration = call(lib.fusion_frame, np.ascontiguousarray(depth.squeeze()), depth.shape[-1], z)
    if not np.isfinite(z).all() or np.min(z) <= 0:
        raise ValueError("Bad depth values")
    return z, duration


htp = Htp(cache=args.cache)
if args.compare:
    opt = ort.SessionOptions()
    opt.intra_op_num_threads = 4
    opt.add_session_config_entry("session.intra_op.allow_spinning", "0")
    cpu = ort.InferenceSession("depth-anything-v2-small.onnx", opt, providers=["CPUExecutionProvider"])
rgb = np.empty((518, 518, 3), np.float32)
with ThreadPoolExecutor(max_workers=1) as worker:
    for photo in args.photos:
        print(photo.name, "decode_ms", call(lib.read_pair, bytes(photo)), flush=True)
        times = []
        for i in range(args.runs + 1):
            start = perf_counter()
            stereo = worker.submit(call, lib.stereo_frame, 0 if args.sparse else args.grid)
            call(lib.resize_left, rgb)
            x = htp.encode(rgb)
            t = perf_counter()
            pred = htp.run(x)
            ms = (perf_counter() - t) * 1000
            relative = htp.decode(pred)
            stereo_ms = stereo.result()
            z, fuse_ms = fuse(relative)
            row = [stereo_ms, ms, fuse_ms, (perf_counter() - start) * 1000]
            row.append(lib.gpu_ms())
            print("stereo/htp/fuse/total/gpu ms", np.round(row, 2), "accepted", lib.accepted_count(), flush=True)
            if i:
                times.append(row)
        print("p50", np.round(np.median(times, axis=0), 2))
        print("p95", np.round(np.percentile(times, 95, axis=0), 2))
        if args.output:
            args.output.mkdir(parents=True, exist_ok=True)
            np.save(args.output / (photo.stem + "-z.npy"), z)
        if not args.compare:
            continue
        norm = (rgb - np.float32([.485, .456, .406])) / np.float32([.229, .224, .225])
        a = np.ascontiguousarray(norm.transpose(2, 0, 1)[None])
        original = cpu.run(None, {"pixel_values": a})[0].squeeze()
        baseline, _ = fuse(original)
        diff = np.abs(z - baseline) * 1000
        print("relative r", np.corrcoef(relative.ravel(), original.ravel())[0, 1],
              "Z abs diff mm (mean, p50, p95, p99)", np.round([diff.mean(), *np.percentile(diff, [50, 95, 99])], 2))
        if args.output:
            np.save(args.output / (photo.stem + "-cpu.npy"), baseline)
htp.report()
