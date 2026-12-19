"""Update only vertical alignment from A4 bursts with limited image coverage."""
import argparse
import json
from pathlib import Path

import cv2 as cv
import numpy as np
from scipy.optimize import least_squares

from solve import ROOT, PATTERN, detect, frames, geometry, intrinsic, triangulate


def recover(jpeg):
    """Fallback for soft corners or partial detections at half resolution."""
    if not jpeg:
        return None
    im = cv.imdecode(np.frombuffer(jpeg, np.uint8), cv.IMREAD_GRAYSCALE | cv.IMREAD_IGNORE_ORIENTATION)
    if im is None or im.shape != (1520, 3040):
        return None
    grid = np.indices(PATTERN[::-1])[::-1].reshape(2, -1).T.astype(np.float32)
    points, sharpness = [], []
    for gray in np.hsplit(im, 2):
        gray = np.ascontiguousarray(gray)
        ok, p = cv.findChessboardCornersSB(gray, PATTERN, flags=cv.CALIB_CB_NORMALIZE_IMAGE)
        if not ok:
            return None
        p = p.reshape(-1, 2)
        H = cv.findHomography(grid, p)[0]
        if H is None:
            return None
        err = np.linalg.norm(cv.perspectiveTransform(grid[:, None], H)[:, 0]-p, axis=1)
        if np.percentile(err, 95) > 2.5:
            return None
        x, y, w, h = cv.boundingRect(p)
        sharpness.append(float(cv.Laplacian(gray[y:y+h, x:x+w], cv.CV_32F).var()))
        points.append(p.reshape(-1, 2))
    l, r = points
    if np.dot(l[-1]-l[0], r[-1]-r[0]) < 0:
        r = r[::-1].copy()
    if np.max(abs(l[:, 1]-r[:, 1])) > 100:
        return None
    return l, r, min(sharpness)


def distinct(pairs):
    kept = {}
    for key in sorted(pairs, key=lambda k: -pairs[k][2]):
        p = pairs[key][0]
        if not any(min(np.linalg.norm(p-q, axis=1).mean(), np.linalg.norm(p-q[::-1], axis=1).mean())
                   < 24 for q, _, _ in kept.values()):
            kept[key] = pairs[key]
    return kept


def equations(samples, model):
    # Same rectification as native/stereo.cpp, expressed at full resolution.
    K, J, R, T = model
    u = (-R.T @ T).ravel()
    u /= np.linalg.norm(u)
    v = np.cross([0, 0, 1], u)
    v /= np.linalg.norm(v)
    D = np.stack([u, v, np.cross(u, v)])
    A = intrinsic(K[0, 0], [760, 760]) @ D
    left, right = [], []
    for i, H in enumerate([A @ np.linalg.inv(K), A @ R.T @ np.linalg.inv(J)]):
        p = np.vstack([pair[i] for pair in samples]).astype(float)
        coords = cv.perspectiveTransform(p[:, None], H)[:, 0]
        if i == 0:
            left = coords
        else:
            right = coords
    disparity = left[:, 0]-right[:, 0]
    X = np.column_stack([np.ones(len(left)), (right-760)/760, (disparity-140)/200])
    return X, left[:, 1]-right[:, 1]


def fit(samples, model):
    if len(samples) < 10:
        raise ValueError("Need at least ten different poses")
    X, dy = equations(samples, model)
    if np.linalg.cond(X) > 100:
        raise ValueError("Insufficient position or distance variation")
    result = least_squares(lambda p: X @ p - dy, np.zeros(4), loss="soft_l1", f_scale=.4)
    if not result.success or not np.isfinite(result.x).all() or np.max(abs(result.x)) > 12:
        raise ValueError("Unstable vertical correction")
    return result.x


def evaluate(samples, model, coeff):
    X, dy = equations(samples, model)
    return dict(count=len(samples), before_px=np.percentile(abs(dy), [50, 95]).tolist(),
                after_px=np.percentile(abs(dy-X @ coeff), [50, 95]).tolist())


def solve_vertical(paths, source):
    base = json.loads(source.read_bytes())
    model = geometry(base)
    pairs, checks, counts = {}, {}, {}
    for path in paths:
        for name, distance, jpeg in frames(path):
            sid = name.split("/")[0]
            counts[sid] = counts.get(sid, 0)+1
            try:
                pair = detect(jpeg) or recover(jpeg)
            except cv.error:
                pair = None
            if pair is not None:
                if distance is None:
                    pairs[name] = pair
                else:
                    checks[name] = (pair, distance)
    poses = distinct(pairs)
    coeff = fit(list(poses.values()), model)
    overall = evaluate(list(pairs.values()), model, coeff)
    folds = {}
    for sid in counts:
        other = {k: v for k, v in pairs.items() if not k.startswith(sid+"/")}
        test = [v for k, v in pairs.items() if k.startswith(sid+"/")]
        training = distinct(other)
        if len(training) >= 10 and test:
            candidate = fit(list(training.values()), model)
            folds[sid] = evaluate(test, model, candidate)
    if any(v["before_px"][1] <= v["after_px"][1] for v in [overall, *folds.values()]):
        raise ValueError("Vertical alignment failed to improve in at least one evaluation")
    base["rectified_vertical_px"] = coeff.tolist()
    report = dict(total=counts, used=list(poses), all_pairs=overall, held_out=folds,
                  board_centers={k: [*p[0].mean(0).tolist(), triangulate(model, p)]
                                 for k, p in pairs.items()},
                  checks={k: dict(reference_mm=distance, original_geometry_mm=triangulate(model, pair))
                          for k, (pair, distance) in checks.items()})
    return report, base


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sessions", type=Path, nargs="+")
    parser.add_argument("--base", type=Path, default=ROOT/"scene/fit.json")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    cv.setNumThreads(4)
    report, profile = solve_vertical(args.sessions, args.base)
    args.out.mkdir(parents=True, exist_ok=False)
    for name, value in [("report.json", report), ("fit.candidate.json", profile)]:
        (args.out/name).write_text(json.dumps(value, indent=2, allow_nan=False)+"\n", encoding="utf8")
    print("Distinct poses", len(report["used"]))
    print("Absolute vertical error [median, p95]", report["all_pairs"])
    print("Leave one session out", report["held_out"])
