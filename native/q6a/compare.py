"""Compare grids against fixed 760 + FP32 reference. Run with the desktop project's NumPy/OpenCV."""
import argparse
from pathlib import Path

import cv2 as cv
import numpy as np

parser = argparse.ArgumentParser()
parser.add_argument("directory", type=Path, help="Folder with GRID-NAME-{z,cpu}.npy files")
folder = parser.parse_args().directory
colors = np.array([[67,152,255], [119,221,250], [180,215,106],
                   [180,156,40], [160,93,51], [75,32,34]])
ramp = np.array([np.interp(np.arange(256), np.arange(6)*51, c) for c in colors.T]).T.round().astype(np.uint8)
for path in sorted(folder.glob("760-*-cpu.npy")):
    name = path.name[4:-8]
    base = np.load(path)
    low, high = np.percentile(base, [.1, 99.9])
    low = np.floor(low * 10) / 10
    high = max(low + .5, np.ceil(high * 10) / 10)
    for grid in (760, 380, 256):
        prefix = folder / f"{grid}-{name}-z"
        if not prefix.with_suffix(".npy").exists():
            continue
        depth = np.load(prefix.with_suffix(".npy"))
        assert depth.shape == base.shape == (1520, 1520) and np.isfinite(depth).all()
        mm = np.abs(depth - base) * 1000
        print(name, grid, "mean/p50/p95/p99/max mm", np.round([mm.mean(), *np.percentile(mm, [50,95,99]), mm.max()], 1))
        index = np.clip(np.rint((depth-low)*255/(high-low)), 0, 255).astype(np.uint8)
        for suffix, pixels in [("color", ramp[index]), ("mm", np.rint(depth*1000).astype(np.uint16))]:
            ok, data = cv.imencode(".png", pixels)
            if not ok:
                raise RuntimeError("PNG encode failed")
            data.tofile(str(prefix) + "-" + suffix + ".png")
