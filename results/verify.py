"""Validate the archived regression data offline. No inference or board required."""

import json
from pathlib import Path

import cv2 as cv
import numpy as np

ROOT = Path(__file__).resolve().parent
Q6 = ROOT / "q6a"
SCENES = ("reference", "bed", "door")


def read_image(path, shape, dtype):
    image = cv.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv.IMREAD_UNCHANGED)
    if image is None or image.shape != shape or image.dtype != dtype:
        raise ValueError(f"Invalid image: {path}")
    return image


def depth(prefix):
    read_image(prefix.with_name(prefix.name + "-color.png"), (1520, 1520, 3), np.uint8)
    mm = read_image(prefix.with_name(prefix.name + "-mm.png"), (1520, 1520), np.uint16)
    if not mm.min():
        raise ValueError(f"Missing depth: {prefix}")
    return mm.astype(np.float64) / 10  # centimetres


def frames(tag):
    text = (Q6 / f"{tag}.log").read_text(encoding="utf-8")
    groups = {}
    for line in text.splitlines():
        if " decode_ms " in line:
            name = Path(line.split(" decode_ms ")[0]).stem
            groups[name] = []
        elif line.startswith("stereo/htp/"):
            row = np.fromstring(line.split("[")[1].split("]")[0], sep=" ")
            if tag == "sparse":
                row = np.append(row, int(line.split("accepted ")[1]))
            groups[name].append(row)
    count = sum(map(len, groups.values()))
    if (tuple(groups) != SCENES or "CPU ops Counter()" not in text
            or f"Counter({{'QNNExecutionProvider': {count}}})" not in text):
        raise ValueError(f"Unexpected inputs or execution providers in {tag}.log")
    return {key: np.array(rows[1:]) for key, rows in groups.items()}  # skip warmup


def check_win32(name):
    depth(ROOT / "win32" / name)
    lines = (ROOT / "win32" / f"{name}.log").read_text(encoding="utf-8").splitlines()
    table = {parts[0]: list(map(float, parts[1:])) for parts in
             (s.split(",") for s in lines) if parts[0].isdigit() or parts[0] in ("p50", "p95")}
    data = np.array([table[str(i)] for i in range(1, 21)])
    np.testing.assert_allclose(np.median(data, axis=0), table["p50"], atol=.011)
    np.testing.assert_allclose(np.sort(data, axis=0)[18], table["p95"], atol=.011)


def main():
    stats = json.loads((Q6 / "metrics.json").read_text(encoding="utf-8"))
    runs = {tag: frames(tag) for tag in ("760", "380", "sparse")}
    for name in SCENES:
        read_image(ROOT.parent / "scene" / f"{name}.jpg", (1520, 3040, 3), np.uint8)
        check_win32(name)
        reference = depth(Q6 / f"760-{name}")
        for tag, scenes in runs.items():
            ref = stats[name][tag]
            data = scenes[name]
            if len(data) != ref["frames"]:
                raise ValueError(f"Unexpected frame count for {tag}/{name}")
            fields = ["stereo_ms", "htp_ms", "fuse_ms", "total_ms"]
            if tag == "sparse":
                fields += ["gpu_ms", "accepted"]
            np.testing.assert_allclose(np.median(data, axis=0), [ref[k] for k in fields])
            np.testing.assert_allclose(np.percentile(data[:, 3], 95), ref["p95_ms"])
            diff = np.abs(depth(Q6 / f"{tag}-{name}") - reference)
            # Both depths are rounded to millimetres. Their difference can shift by 1 mm.
            np.testing.assert_allclose(
                [diff.mean(), *np.percentile(diff, [50, 95, 99]), diff.max()],
                [ref[k] for k in ("mae_cm", "p50_cm", "p95_cm", "p99_cm", "max_cm")],
                atol=.101, rtol=0, err_msg=f"{tag}/{name}",
            )
        print(f"{name}: Win32 and Q6A data verified")


if __name__ == "__main__":
    main()
