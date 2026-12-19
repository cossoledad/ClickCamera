"""Offline calibration for paired ClickCamera bursts. Never edits the live fit."""
import argparse
import json
import re
import zipfile
from contextlib import nullcontext
from pathlib import Path

import cv2 as cv
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SIZE = (1520, 1520)
PATTERN = (6, 9)
CRITERIA = (cv.TERM_CRITERIA_COUNT | cv.TERM_CRITERIA_EPS, 60, 1e-8)


def frames(path):
    with (nullcontext(None) if path.is_dir() else zipfile.ZipFile(path)) as archive:
        def read(name):
            if archive:
                if archive.getinfo(name).file_size > 24 << 20:
                    raise ValueError("Oversize file " + name)
                return archive.read(name)
            return (path/name).read_bytes()
        meta = json.loads(read("session.json"))
        if meta["pattern"] != list(PATTERN) or meta["square_mm"] != 25:
            raise ValueError("Expected ClickCamera 6 x 9 target")
        for item in meta["frames"]:
            fid = item["id"]
            if not re.fullmatch(r"[0-9]{4}", fid):
                raise ValueError("Invalid frame name")
            name = meta["id"] + "/" + fid
            try:
                jpeg = read(fid+".jpg")
            except (KeyError, FileNotFoundError):
                jpeg = None
            yield name, meta.get("distance"), jpeg


def corners(gray):
    small = cv.resize(gray, (760, 760), interpolation=cv.INTER_AREA)
    ok, p = cv.findChessboardCorners(small, PATTERN, flags=cv.CALIB_CB_ADAPTIVE_THRESH |
                                    cv.CALIB_CB_NORMALIZE_IMAGE)
    if not ok:
        ok, p = cv.findChessboardCornersSB(small, PATTERN, flags=cv.CALIB_CB_NORMALIZE_IMAGE)
    if not ok:
        return None
    p = p.reshape(-1, 2)*2 + .5
    cv.cornerSubPix(gray, p, (6, 6), (-1, -1), CRITERIA)
    # Reject spurious grids and motion blur using a planar fit and local contrast.
    grid = np.indices(PATTERN[::-1])[::-1].reshape(2, -1).T.astype(np.float32)
    H = cv.findHomography(grid, p)[0]
    if H is None:
        return None
    projected = cv.perspectiveTransform(grid[:, None], H)[:, 0]
    if np.quantile(np.linalg.norm(projected-p, axis=1), .95) > 2.5:
        return None
    x, y, w, h = cv.boundingRect(p)
    sharp = cv.Laplacian(gray[y:y+h, x:x+w], cv.CV_32F).var()
    return p, float(sharp)


def detect(jpeg):
    if not jpeg:
        return
    im = cv.imdecode(np.frombuffer(jpeg, np.uint8), cv.IMREAD_GRAYSCALE | cv.IMREAD_IGNORE_ORIENTATION)
    if im is None or im.shape != (1520, 3040):
        return
    a, b = [corners(np.ascontiguousarray(g)) for g in np.hsplit(im, 2)]
    if a is None or b is None:
        return
    l, r = a[0], b[0]
    if np.dot(l[-1]-l[0], r[-1]-r[0]) < 0:
        r = r[::-1].copy()
    if np.max(np.abs(l[:, 1]-r[:, 1])) > 100:
        return
    return l, r, min(a[1], b[1])


def intrinsic(f, c):
    return np.array([[f, 0., c[0]], [0., f, c[1]], [0., 0., 1.]])


def geometry(fit):
    f, delta = fit["focal_left_and_right_minus_left_px"]
    R = cv.Rodrigues(np.array(fit["left_to_right_rotvec_rad"], float))[0]
    T = -R @ np.array(fit["right_center_left_m"]).reshape(3, 1)*1000
    return (intrinsic(f, fit["principal_left_xy_px"]),
            intrinsic(f+delta, fit["principal_right_xy_px"]), R, T)


def fit_stereo(samples, world, initial):
    # Match native/stereo.cpp: one focal length per eye, no distortion terms.
    flags = (cv.CALIB_USE_INTRINSIC_GUESS | cv.CALIB_FIX_ASPECT_RATIO |
             cv.CALIB_ZERO_TANGENT_DIST | cv.CALIB_FIX_K1 | cv.CALIB_FIX_K2 |
             cv.CALIB_FIX_K3 | cv.CALIB_USE_LU)
    result = cv.stereoCalibrateExtended(
        [world]*len(samples), [s[0] for s in samples], [s[1] for s in samples],
        initial[0].copy(), np.zeros(5), initial[1].copy(), np.zeros(5), SIZE,
        None, None, flags=flags, criteria=CRITERIA)
    rms, K, _, J, _, R, T = result[:7]
    errors = np.max(result[-1].reshape(len(samples), -1), axis=1)
    if not np.isfinite(rms) or min(K[0, 0], J[0, 0]) <= 0:
        raise ValueError("Invalid fit. Repeat with more tilted views")
    return (K, J, R, T), rms, errors


def triangulate(model, sample):
    K, J, R, T = model
    P, Q = K @ np.eye(3, 4), J @ np.hstack([R, T])
    a, b = sample[:2]
    xyz = cv.triangulatePoints(P, Q, a.T.astype(float), b.T.astype(float))
    pts = (xyz[:3]/xyz[3]).T
    if not np.isfinite(pts).all() or pts[:, 2].min() <= 0:
        raise ValueError("Invalid triangulation. Check camera order and pose diversity")
    return float(np.linalg.norm(pts.mean(axis=0)))


def solve(paths, square):
    if not 20 <= square <= 30:
        raise ValueError("Check actual square size in mm")
    old = geometry(json.loads((ROOT/"scene/fit.json").read_bytes()))
    world = np.zeros((54, 3), np.float32)
    world[:, :2] = np.indices(PATTERN[::-1])[::-1].reshape(2, -1).T * square
    skipped, usable, validation = {}, {}, {}
    for path in paths:
        for name, distance, jpeg in frames(path):
            if name in usable or name in validation or name in skipped:
                continue
            try:
                pair = detect(jpeg)
            except cv.error:
                pair = None
            if pair is None:
                skipped[name] = "missing or unstable corners"
            elif distance is not None:
                validation[name] = (distance, pair)
            else:
                usable[name] = pair
    kept = {}
    for name in sorted(usable, key=lambda k: -usable[k][2]):
        p = usable[name][0]
        if any(min(np.linalg.norm(p-q, axis=1).mean(), np.linalg.norm(p-q[::-1], axis=1).mean())
               < 24 for q, _, _ in kept.values()):
            skipped[name] = "duplicate"
        else:
            kept[name] = usable[name]
    # Keep a spatially diverse subset to bound the joint optimization runtime.
    if len(kept) > 50:
        points = np.array([p[0] for p in kept.values()])
        chosen, radius = [0], np.full(len(kept), np.inf)
        while len(chosen) < 50:
            diff = points - points[chosen[-1]]
            radius = np.minimum(radius, np.mean(diff**2, axis=(1, 2)))
            chosen.append(int(radius.argmax()))
        for i, key in enumerate(list(kept)):
            if i not in chosen:
                skipped[key] = "subsampled"
                del kept[key]
    for step in range(3):
        if len(kept) < 12:
            raise ValueError(f"Only {len(kept)} distinct usable training poses. Need at least 12")
        model, rms, errors = fit_stereo(list(kept.values()), world, old)
        mad = np.median(abs(errors - np.median(errors)))
        limit = max(.7, np.median(errors) + 4*1.4826*mad)
        if step == 2 or max(errors) <= limit:
            break
        for key, err in zip(list(kept), errors):
            if err > limit:
                skipped[key] = "reprojection outlier"
                del kept[key]
    K, J, R, T = model
    center = (-R.T @ T).ravel()
    baseline = float(np.linalg.norm(center))
    fit = dict(focal_left_and_right_minus_left_px=[float(K[0,0]), float(J[0,0]-K[0,0])],
               principal_left_xy_px=K[:2,2].tolist(), principal_right_xy_px=J[:2,2].tolist(),
               inverse_radial_left=[0., 0.], inverse_radial_right=[0., 0.],
               left_to_right_rotvec_rad=cv.Rodrigues(R)[0].ravel().tolist(),
               right_center_left_m=(center/1000).tolist())
    A, B, P, Q = cv.stereoRectify(K, None, J, None, SIZE, R, T)[:4]
    vertical, normals = [], []
    for l, r, _ in kept.values():
        a = cv.undistortPoints(l, K, None, R=A, P=P)
        b = cv.undistortPoints(r, J, None, R=B, P=Q)
        vertical.extend(abs(a[:, 0, 1]-b[:, 0, 1]))
        ok, rv, _ = cv.solvePnP(world, l, K, None)
        if ok:
            normals.append(cv.Rodrigues(rv)[0][:, 2])
    warnings = []
    if len(kept) < 20:
        warnings.append("Few independent training poses")
    if not normals or min(np.ptp(np.array(normals)[:, :2], axis=0)) < .45:
        warnings.append("Insufficient tilt diversity")
    if min(np.ptp(np.vstack([p[0] for p in kept.values()]), axis=0)) < 1000:
        warnings.append("Limited image coverage")
    if abs(baseline-120) > 3 or center[0] < 0 or rms > .7 or np.percentile(vertical, 95) > 1:
        warnings.append("Check baseline, board size and reprojection errors before use")
    checks = []
    for name, (distance, pair) in validation.items():
        before, after = triangulate(old, pair), triangulate(model, pair)
        checks.append(dict(frame=name, reference_mm=distance, old_mm=before, new_mm=after,
                           old_error_mm=before-distance, new_error_mm=after-distance))
    if not checks:
        warnings.append("No independent distance measurements")
    report = dict(square_mm=square, baseline_mm=baseline, stereo_rms_px=rms,
                  rectified_vertical_p95_px=float(np.percentile(vertical, 95)),
                  used=list(kept), worst_eye_rms_px=dict(zip(kept, errors.tolist())),
                  skipped=skipped, validation=checks, warnings=warnings)
    return report, fit


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sessions", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, required=True, help="New output directory")
    parser.add_argument("--square-mm", type=float, default=25.)
    args = parser.parse_args()
    report, candidate = solve(args.sessions, args.square_mm)
    args.out.mkdir(parents=True, exist_ok=False)
    for name, obj in [("report.json", report), ("fit.candidate.json", candidate)]:
        (args.out/name).write_text(json.dumps(obj, indent=2, allow_nan=False)+"\n", encoding="utf8")
    print("Training poses", len(report["used"]), "validation pairs", len(report["validation"]))
    print("Baseline (mm)", report["baseline_mm"], "RMS (px)", report["stereo_rms_px"])
    for msg in report["warnings"]:
        print("WARNING", msg)
