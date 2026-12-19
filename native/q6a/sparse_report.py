"""Offline report for the three paired captures. No images leave this machine."""
import argparse
import base64
import json
from pathlib import Path

import cv2 as cv
import numpy as np

p = argparse.ArgumentParser()
p.add_argument("directory", type=Path)
p.add_argument("--cpu", type=Path, help="Optional folder with original 760-*-cpu.npy depth maps")
p.add_argument("pairs", nargs=3, type=Path, metavar="JPG", help="reference, bed, door")
args = p.parse_args()
folder = args.directory
names = ["reference", "bed", "door"]
labels = ["瓷砖墙", "衣柜与床", "门与杯子"]
methods = ["760", "380", "sparse"]


def timings(tag):
    runs = []
    for line in (folder / f"{tag}.log").read_text(encoding="utf8").splitlines():
        if " decode_ms " in line:
            if len(runs) >= len(names) or line.split(" decode_ms ")[0] != args.pairs[len(runs)].name:
                raise ValueError(f"Photo order in {tag}.log does not match the input arguments")
            runs.append([])
        if line.startswith("stereo/htp/"):
            ms = np.fromstring(line.split("[")[1].split("]")[0], sep=" ")
            n = int(line.split("accepted")[-1]) if "accepted" in line else 0
            runs[-1].append([*ms, n])
    assert len(runs) == 3 and all(len(r) > 1 for r in runs)
    return [np.array(r[1:]) for r in runs]


def load_depth(tag, name, pair):
    # Read the directory layout written by pipeline.py, or the flat archive layout.
    path = folder / tag / f"{pair.stem}-z.npy"
    return np.load(path if path.exists() else folder / f"{tag}-{name}.npy")


def uri(img, ext=".png"):
    ok, data = cv.imencode(ext, img)
    if not ok:
        raise RuntimeError("image encoding failed")
    return "data:image/" + ext[1:] + ";base64," + base64.b64encode(data).decode("ascii")


times = {m: timings(m) for m in methods}
stops = np.array([[67,152,255], [119,221,250], [180,215,106],
                  [180,156,40], [160,93,51], [75,32,34]])
lut = np.stack([np.interp(np.arange(256), np.arange(6)*51, c)
                for c in stops.T], axis=1).round().astype(np.uint8)
scenes, metrics, panels = [], {}, []
for i, (name, title, pair) in enumerate(zip(names, labels, args.pairs)):
    image = cv.imdecode(np.frombuffer(pair.read_bytes(), np.uint8), cv.IMREAD_COLOR)
    if image is None or image.shape != (1520, 3040, 3):
        raise ValueError(f"Expected a 3040 x 1520 stereo pair: {pair}")
    left = image[:, :1520]
    gray = cv.cvtColor(left, cv.COLOR_BGR2GRAY).astype(np.float32)
    weak = cv.blur(gray**2, (15, 15)) - cv.blur(gray, (15, 15))**2 < 16
    z = {m: load_depth(m, name, pair) for m in methods}
    ref = z["760"]
    original = np.load(args.cpu / f"760-{name}-cpu.npy") if args.cpu else None
    assert all(a.shape == (1520, 1520) and np.isfinite(a).all() and a.min() > 0 for a in z.values())
    edge = cv.morphologyEx(ref, cv.MORPH_GRADIENT, np.ones((9, 9), np.uint8)) > .1
    lo, hi = np.percentile(ref, [.1, 99.9])
    lo, hi = np.floor(lo*10)/10, np.ceil(hi*10)/10
    row = {"name": title, "lo": lo, "hi": hi, "input": uri(cv.resize(left, (760, 760), interpolation=cv.INTER_AREA), ".jpeg")}
    stats = metrics[name] = {}
    panel = []
    for m in methods:
        ms = times[m][i]
        median = np.median(ms, axis=0)
        diff = np.abs(z[m] - ref) * 100
        smooth = np.abs(z[m] - cv.GaussianBlur(z[m], (9, 9), 2)) * 1000
        stats[m] = {
            "frames": len(ms), "stereo_ms": median[0], "htp_ms": median[1],
            "fuse_ms": median[2], "total_ms": median[3], "p95_ms": np.percentile(ms[:, 3], 95),
            "gpu_ms": median[4] if m == "sparse" else None, "accepted": int(median[-1]) if m == "sparse" else None,
            "mae_cm": diff.mean(), "p50_cm": np.median(diff), "p95_cm": np.percentile(diff, 95),
            "p99_cm": np.percentile(diff, 99), "max_cm": diff.max(), "over10_pct": 100*(diff > 10).mean(),
            "edge_p95_cm": np.percentile(diff[edge], 95), "weak_p95_cm": np.percentile(diff[weak], 95),
            "flat_highpass_p95_mm": np.percentile(smooth[weak & ~edge], 95)
        }
        if original is not None:
            assert original.shape == ref.shape and np.isfinite(original).all()
            delta = np.abs(z[m] - original) * 100
            stats[m].update(cpu_mae_cm=delta.mean(), cpu_p95_cm=np.percentile(delta, 95))
        depth = np.rint(z[m]*1000).clip(0, 65535).astype(np.uint16)
        pixels = lut[np.clip((z[m]-lo)*255/(hi-lo), 0, 255).round().astype(np.uint8)]
        for kind, arr in (("mm", depth), ("color", pixels)):
            cv.imencode(".png", arr)[1].tofile(str(folder / f"{m}-{name}-{kind}.png"))
        display = cv.resize(pixels, (760, 760), interpolation=cv.INTER_AREA)
        row[m] = uri(display)
        panel.append(cv.resize(display, (320, 320), interpolation=cv.INTER_AREA))
        if m != "760":
            ramp = np.clip(cv.resize(diff, (760, 760), interpolation=cv.INTER_AREA)*255/20, 0, 255)
            heat = cv.applyColorMap(ramp.astype("uint8"), cv.COLORMAP_INFERNO)
            row[m+"Diff"] = uri(heat)
            if m == "sparse":
                panel.append(cv.resize(heat, (320, 320), interpolation=cv.INTER_AREA))
    panels.append(panel)
    row["stats"] = stats
    scenes.append(row)


def convert(v):
    return float(v)


sheet = np.full((1048, 1320, 3), 248, np.uint8)
for j, label in enumerate(("SGBM 760", "SGBM 380", "GPU sparse", "|GPU - 760|   0-20 cm")):
    cv.putText(sheet, label, (8 + 328*j, 38), cv.FONT_HERSHEY_SIMPLEX, .76,
               (75, 60, 36), 2, cv.LINE_AA)
    for i, panel in enumerate(panels):
        x, y = 8 + 328*j, 64 + 328*i
        sheet[y:y+320, x:x+320] = panel[j]
cv.imencode(".png", sheet)[1].tofile(str(folder / "overview.png"))
(folder / "metrics.json").write_text(json.dumps(metrics, indent=2, default=convert), encoding="utf8")
template = Path(__file__).with_name("sparse_report.html").read_text(encoding="utf8")
(folder / "Q6A.html").write_text(template.replace("/*DATA*/[]", json.dumps(scenes, default=convert)), encoding="utf8")
