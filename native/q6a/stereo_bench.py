"""Time sparse matching without model initialization, decoding or fusion."""
import ctypes as c
import argparse
import os
from time import perf_counter
import numpy as np

parser = argparse.ArgumentParser()
parser.add_argument("photos", nargs="+")
parser.add_argument("--runs", type=int, default=50)
args = parser.parse_args()
if args.runs < 1:
    parser.error("--runs must be positive")
lib = c.CDLL("./probe.so")
lib.read_pair.argtypes = [c.c_char_p]
lib.stereo_frame.argtypes = [c.c_int]
lib.gpu_ms.restype = c.c_double
for photo in args.photos:
    if lib.read_pair(os.fsencode(photo)):
        raise RuntimeError(photo)
    rows = []
    for i in range(args.runs + 1):
        t = perf_counter()
        if lib.stereo_frame(0):
            raise RuntimeError("sparse stereo failed")
        total = (perf_counter() - t) * 1000
        if i:
            rows.append((total, lib.gpu_ms()))
    print(os.path.basename(photo), args.runs, "stereo/gpu ms p50 p95",
          np.round(np.percentile(rows, [50, 95], axis=0), 2).tolist(), flush=True)
