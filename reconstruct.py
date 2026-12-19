"""Reconstruct a 3040 x 1520 stereo image. Only fixed mode uses reference geometry."""

import os
import sys

os.environ["OPENBLAS_NUM_THREADS"] = "1"
import argparse
import base64
import json
from pathlib import Path

import cv2 as c
import numpy as np
from scipy.optimize import least_squares
from scipy.signal import find_peaks
from scipy.spatial.transform import Rotation

ROOT = Path(__file__).resolve().parent
SCENE = ROOT / "scene"
MODULE = json.loads((SCENE / "module.json").read_text(encoding="utf-8"))
BASELINE = MODULE["baseline_mm"] / 1000
TILE_PITCH = MODULE["tile_pitch_mm"] / 1000
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("pair", type=Path, nargs="?")
parser.add_argument(
    "--mode",
    choices=["adaptive", "fixed"],
    help="Defaults to adaptive for supplied files and fixed for the built-in reference.",
)
parser.add_argument(
    "--refit",
    action="store_true",
    help="Re-estimate geometry instead of using the fixed scene.",
)
parser.add_argument("--out", type=Path, default=Path("reconstruction"))
args = parser.parse_args()
if args.mode is None:
    args.mode = "adaptive" if args.pair is not None else "fixed"
if args.refit and args.mode != "fixed":
    parser.error("--refit requires --mode fixed and the original tiled scene")
if args.pair is None:
    args.pair = SCENE / "reference.jpg"
if args.out.resolve() in {SCENE.resolve(), (ROOT / "depth_result").resolve()}:
    parser.error("Choose a separate output folder to preserve the reference scene.")
im = c.imdecode(np.frombuffer(args.pair.read_bytes(), np.uint8), c.IMREAD_COLOR)
if im is None or im.shape[:2] != (1520, 3040):
    raise ValueError("This model requires the original 3040 x 1520 pair")
gray = [c.cvtColor(i, c.COLOR_BGR2GRAY) for i in np.hsplit(im, 2)]


def match():
    sift = c.SIFT_create(contrastThreshold=0.013)
    A, B = [
        sift.detectAndCompute(c.createCLAHE(2, (8, 8)).apply(g), None) for g in gray
    ]
    a, b = A
    d, e = B
    m = c.BFMatcher().knnMatch(b, e, k=2)
    pts = []
    for u, v in m:
        p, q = a[u.queryIdx], d[u.trainIdx]
        x, y = p.pt
        X, Y = q.pt
        if u.distance < 0.82 * v.distance and 45 < x - X < 410 and 0 < Y - y < 38:
            pts.append((x, y, X, Y, u.distance / v.distance))
    return np.array(pts)


# sampled stripe positions x for given y and index of first stripe
groups = [
    [
        [
            (900, -5, [296, 352, 394, 440, 473, 505]),
            (1100, -5, [311, 365, 406, 445, 482, 514]),
            (1470, -9, [82, 160, 228, 292, 343, 389, 430, 466, 500, 534]),
        ],
        [
            (900, -4, [375, 440, 495, 540, 580, 618]),
            (1100, -4, [292, 365, 426, 476, 518, 559, 595]),
            (1470, -5, [50, 144, 224, 292, 352, 404, 449, 490, 527]),
        ],
    ],
    [
        [
            (900, -6, [46, 118, 183, 241, 292, 339, 378, 418, 452, 482, 516]),
            (1100, -7, [3, 72, 141, 204, 260, 310, 355, 395, 431, 465, 496]),
            (1470, -7, [49, 121, 188, 247, 297, 343, 388, 426, 460]),
        ],
        [
            (1000, -5, [78, 177, 262, 333, 392, 445, 492, 538]),
            (1200, -4, [82, 171, 250, 317, 372, 422, 474, 513]),
            (1470, -3, [49, 134, 209, 272, 329, 379, 426, 464]),
        ],
    ],
]


def data(G):
    return np.array(
        [
            (d, i + k, x, y)
            for d, g in enumerate(G)
            for y, i, X in g
            for k, x in enumerate(X)
        ]
    ).T


def resid(h, dat):
    d, i, x, y = dat
    Q = np.linalg.inv(np.r_[h, 1].reshape(3, 3))
    m = Q[d.astype(int)] - i[:, None] * Q[2]
    return (m[:, 0] * x + m[:, 1] * y + m[:, 2]) / np.hypot(m[:, 0], m[:, 1])


def initial(k):
    dat = data(groups[k])
    H = [45, 7, [515, 397][k], -102, 125, [1117, 1131][k], 0, 0]
    h = least_squares(resid, H, args=(dat,), loss="soft_l1").x
    return np.r_[h, 1].reshape(3, 3)


def stripes(k):
    a = c.GaussianBlur(gray[k].astype("float32"), (3, 7), 0.7, sigmaY=1.55)
    out = []
    for y in range(6, 1516, 7):
        f = a[y]
        p, pr = find_peaks(-f, prominence=4, distance=7)
        for x, v in zip(p, pr["prominences"]):
            if not 5 < x < 755:
                continue
            if k == 0 and not (
                (
                    y > 764
                    and max(0, 360 - (y - 764) * 0.4) < x < 620
                    and (y < 1130 or y > 1425 or x > 372)
                )
                or (x < 160 and y < 345 - 1.3 * x)
                or (x > 668 and y < 355 and x < 752)
            ):
                continue
            if k == 1 and not (
                (
                    y > 784
                    and 12 < x < 526
                    and (y > 940 or x > 114)
                    and (y < 1200 or x > 57)
                )
                or (
                    y < 740
                    and 438 + y * 0.06 < x < min(685, 548 + (750 - y) * 0.35)
                    and x > 548 - 0.60 * y
                )
            ):
                continue
            off = np.arange(-3, 4)
            w = np.maximum(0, np.mean(f[[x - 5, x + 5]]) - f[x + off])
            if w.sum() < 8:
                continue
            out.append((x + w @ off / w.sum(), y, v))
    return np.array(out).T


def assign(h, s, maxerr=7):
    x, y, _v = s
    g = np.linalg.inv(h) @ np.array([x, y, x * 0 + 1])
    d = np.tile([0, 1], x.size)
    dat = np.array([d, (g[:2] / g[2]).T.flatten().round(), x.repeat(2), y.repeat(2)])
    r = abs(resid(h.flatten()[:8], dat)).reshape(-1, 2)
    ids = 2 * np.arange(len(x)) + np.argmin(r, axis=1)
    return dat[:, ids[r.min(axis=1) < maxerr]]


def refine(k):
    H = initial(k)
    S = stripes(k)
    for j in range(10):
        dat = assign(H, S, 8 if j < 4 else 4)
        h = least_squares(
            resid,
            H.flatten()[:8],
            args=(dat,),
            loss="cauchy",
            f_scale=2 if j < 4 else 1,
        ).x
        H = np.r_[h, 1].reshape(3, 3)
    return H, S, dat


def rad(dat, ks, pp=(760, 760)):
    d, i, x, y = dat
    r = ((x - pp[0]) ** 2 + (y - pp[1]) ** 2) * 1e-6
    k = ks[0] * r + ks[1] * r * r
    return np.array([d, i, x + (x - pp[0]) * k, y + (y - pp[1]) * k])


# The two inverse radial terms are zero for the pinhole module. They are retained
# for interpreting the original hand-modelled depth priors.
# Pose is in the left frame. The first two columns of M span the tile plane.
# T is the chosen grout intersection. C is the right centre. R maps left axes to right axes.


def makeK(f, u, v):
    return np.array([[f, 0, u], [0, f, v], [0, 0, 1.0]])


def setup(p):
    f, fd, u, v, a, b, _k, _l, _r, _t = p[:10]
    K = makeK(f, u, v)
    J = makeK(f + fd, a, b)
    M = Rotation.from_rotvec(p[10:13]).as_matrix()
    T = p[13:16]
    R = Rotation.from_rotvec(p[16:19]).as_matrix()
    C = p[19:22]
    H = K @ np.column_stack((M[:, :2] * TILE_PITCH, T))
    G = J @ R @ np.column_stack((M[:, :2] * TILE_PITCH, T - C))
    return K, J, M, T, R, C, H, G


def start():
    f = 3750
    K = makeK(f, 760, 760)
    H = refine(0)[0]
    A = np.linalg.solve(K, H)
    w = A[:, :2] / np.linalg.norm(A[:, :2], axis=0)
    M = Rotation.from_matrix(np.c_[w, np.cross(*w.T)]).as_rotvec()
    return np.r_[
        f,
        0,
        760,
        760,
        760,
        760,
        0,
        0,
        0,
        0,
        M,
        A[:, 2] * 2.63,
        0,
        -0.013,
        0.003,
        BASELINE,
        0,
        0,
    ]


def undist(xy, pp, k):
    a = xy - pp[:, None]
    r = np.sum(a * a, axis=0) * 1e-6
    return xy + a * (k[0] * r + k[1] * r * r)


def pix(K, xy):
    return (xy - K[:2, 2, None]) / K[0, 0]


def proj(K, xy):
    return xy[:2] / xy[2] * K[0, 0] + K[:2, 2, None]


def projR(p, x, y, X, Y):
    K, J, _M, _T, R, C, _H, _G = setup(p)
    q = np.ones_like(x)
    A = R @ np.vstack([pix(K, undist(np.array([x, y]), K[:2, 2], p[6:8])), q])
    U, V = pix(J, undist(np.array([X, Y]), J[:2, 2], p[8:10]))
    t = R @ C
    z = (t[0] - U * t[2]) / (A[0] - U * A[2])
    return z, (proj(J, A * z - t[:, None])[1] - J[1, 2] - J[0, 0] * V)


# Residuals: grid distances, epipolar error, soft priors on the camera pair.
# Priors favour centred principal points, similar focal lengths and a horizontal baseline.
def err(p, ds, m):
    _K, _J, _M, _T, _R, _C, H, G = setup(p)
    e = [
        resid((h / h[2, 2]).flatten()[:-1], rad(d, k, pp))
        for h, d, k, pp in zip([H, G], ds, [p[6:8], p[8:10]], [p[2:4], p[4:6]])
    ]
    _z, e0 = projR(p, *m)
    return np.concatenate(
        [
            *e,
            e0 * 1.7,
            np.tile(
                np.r_[
                    p[1] / 15,
                    (p[2:6] - 760) / 18,
                    p[20:22] / 0.003,
                ],
                120,
            ),
        ]
    )


# Only optimise the direction of the baseline. Its full 3D norm is measured.
# The focal length in pixels depends on the active crop and manual focus.
def constrained(free):
    q = np.zeros(22)
    q[:6] = free[:6]
    q[10:19] = free[6:15]
    direction = np.r_[1.0, free[15:17]]
    q[19:22] = BASELINE * direction / np.linalg.norm(direction)
    return q


def solve():
    ds = [refine(k)[2] for k in (0, 1)]
    pts = match()
    x, y, _X, Y, _Q = pts.T
    m = pts[(abs(Y - y - 15 - 0.003 * (x - 550)) < 4) & (x < 1410), :4].T
    p = start()
    free = np.r_[p[:6], p[10:19], p[20:22] / p[19]]
    for i in range(3):
        sol = least_squares(
            lambda t: err(constrained(t), ds, m),
            free,
            loss="soft_l1",
            f_scale=1,
            x_scale="jac",
            ftol=1e-8,
        )
        if not sol.success:
            raise RuntimeError(sol.message)
        free = sol.x
        p = constrained(free)
        _K, J, M, T, R, _C, H, G = setup(p)
        print("cost", sol.cost, "p", np.round(p, 5))
        print(
            "normal",
            M[:, 2],
            "wall D",
            T @ M[:, 2],
            "d0",
            p[2] - p[4] - R[0, 2] * J[0, 0],
        )
        for k, h in enumerate([H, G]):
            s = stripes(k)
            d = assign(h / h[2, 2], s, 6)
            ds[k] = d
            e = resid((h / h[2, 2]).flatten()[:-1], d)
            print(k, len(e), np.percentile(abs(e), [25, 50, 75, 90]))
    return p


# Field order matches setup(). Keep the original fit at full precision.
fields = {
    "focal_left_and_right_minus_left_px": 2,
    "principal_left_xy_px": 2,
    "principal_right_xy_px": 2,
    "inverse_radial_left": 2,
    "inverse_radial_right": 2,
    "tile_to_left_rotvec_rad": 3,
    "tile_origin_left_m": 3,
    "left_to_right_rotvec_rad": 3,
    "right_center_left_m": 3,
}


def load_fit(filename):
    fixed = json.loads((SCENE / filename).read_text(encoding="utf-8"))
    if any(len(fixed[key]) != count for key, count in fields.items()):
        raise ValueError("Invalid fixed scene parameters")
    return np.concatenate([fixed[key] for key in fields])


p = solve() if args.refit else load_fit("fit.json")
if (
    abs(np.linalg.norm(p[19:22]) - BASELINE) > 1e-9
    or np.any(p[6:10])
    or MODULE["projection"] != "pinhole"
):
    raise ValueError(
        "Fit does not match the measured pinhole module. Check scene/module.json and --refit."
    )
K, J, M, T, rot, C, H, G = setup(p)
f = p[0]
n = 1520
y, x = np.mgrid[:n, :n].astype("float32")


def ray(x, y):
    return (x - p[2]) / f, (y - p[3]) / f


a, b = ray(x, y)


def dot(v, a=a, b=b):
    return v[0] * a + v[1] * b + v[2]


def plane(i, h=0):
    axis = M[:, i]
    return (T @ axis + h) / dot(axis)


def sample(I, u, v, how=c.INTER_LINEAR):
    return c.remap(I, u.astype("float32"), v.astype("float32"), how)


def stereo():
    U = C / np.linalg.norm(C)
    V = np.cross([0, 0, 1], U)
    V /= np.linalg.norm(V)
    D = np.stack([U, V, np.cross(U, V)])

    def rect(i):
        Q = (np.eye(3) if not i else rot) @ D.T
        F, cx, cy = (K if not i else J)[[0, 0, 1], [0, 2, 2]]
        xx = (x - 760) / f
        yy = (y - 760) / f
        w = F / dot(Q[2], xx, yy)
        u = dot(Q[0], xx, yy) * w
        v = dot(Q[1], xx, yy) * w
        return sample(gray[i], u + cx, v + cy)

    l, r = [c.createCLAHE(2, (12, 12)).apply(rect(i)) for i in [0, 1]]

    def disp(l, r):
        m = c.StereoSGBM_create(
            minDisparity=80,
            numDisparities=352,
            blockSize=5,
            P1=200,
            P2=1000,
            disp12MaxDiff=2,
            preFilterCap=31,
            uniquenessRatio=8,
            speckleWindowSize=70,
            speckleRange=3,
            mode=c.STEREO_SGBM_MODE_SGBM_3WAY,
        )
        return m.compute(l, r) / np.float32(16)

    # pad the images to allow matches at x < maxDisp
    A, B = [c.copyMakeBorder(g, 0, 0, 432, 432, c.BORDER_CONSTANT) for g in (l, r)]
    dl = disp(A, B)[:, 432:-432]
    dr = disp(B[:, ::-1], A[:, ::-1])[:, ::-1][:, 432:-432]
    st = l.astype("float32")
    box = lambda a: c.boxFilter(a, -1, (11, 11))
    ok = (
        (abs(dl - sample(dr, x - dl, y)) < 1.7)
        & (dl > 80)
        & (x > dl + 4)
        & (box(st**2) - box(st) ** 2 > 20)
    )
    u = dot(D[0]) * f / dot(D[2]) + 760
    v = dot(D[1]) * f / dot(D[2]) + 760
    z = (
        f
        * np.linalg.norm(C)
        / np.maximum(sample(dl, u, v, c.INTER_NEAREST), 1)
        / dot(D[2])
    )
    z[sample(ok.astype("uint8"), u, v, c.INTER_NEAREST) == 0] = 0
    return z.astype("float32")


out = args.out
out.mkdir(exist_ok=True, parents=True)
if args.refit:
    groups_fit = np.split(p, np.cumsum(list(fields.values()))[:-1])
    fitted = {key: values.tolist() for key, values in zip(fields, groups_fit)}
    (out / "fit.json").write_text(json.dumps(fitted, indent=2), encoding="utf-8")
if args.mode == "adaptive":
    from adaptive import InsufficientStereo, display_info, estimate

    try:
        z, srcmap = estimate(np.hsplit(im, 2), K, J, C, rot)
    except InsufficientStereo as exc:
        print(exc, file=sys.stderr)
        sys.exit(3)
    ok = srcmap == 1
else:
    # First visible intersection with the stepped room surfaces.
    wall = plane(2)
    panel = plane(0, 0.505) + 0.000115 * (x - 700)
    near = plane(1, 0.38) + 0.000105 * (x - 700)
    back = plane(1, 0) + 0.00013 * (x - 700)
    # Transition lines identified from the image
    boundary = 734 + 0.066 * (x - 685)
    edge = 1130 + 0.062 * (x - 645)
    z = np.where(y < boundary, back, np.where(y < edge, panel, near))
    id = np.where(y < boundary, 3, np.where(y < edge, 4, 5)).astype("uint8")

    def mask(*ps):
        m = np.zeros((n, n), np.uint8)
        c.fillPoly(m, [np.int32(ps)], 1)
        return m > 0

    def put(m, d, k):
        z[m] = d[m] if np.ndim(d) > 0 else d
        id[m] = k

    def transfer_manual_priors(mask):
        """Preserve the implied raw disparity of the original hand-drawn object models.

        The old depths are priors, not measured correspondences. Reproject them to
        the original right image, then triangulate with the constrained pinhole pair.
        Tile/room planes and actual SGBM measurements never use the old camera.
        """
        old = load_fit("prior_fit.json")
        left, right, _, _, r, center, _, _ = setup(old)
        u, v = x[mask], y[mask]
        xy = pix(left, undist(np.array([u, v]), left[:2, 2], old[6:8]))
        rays = np.vstack((xy, np.ones_like(u)))
        ideal = proj(right, r @ (rays * z[mask] - center[:, None]))
        raw = ideal.copy()
        for _ in range(5):
            raw += ideal - undist(raw, right[:2, 2], old[8:10])
        z[mask], _ = projR(p, u, v, *raw)

    put(
        mask((743, 0), (974, 0), (962, 362), (753, 349)),
        plane(0, 1.23) + 0.00015 * (x - 750),
        6,
    )
    put(
        mask((974, 0), (1056, 0), (963, 362)),
        np.minimum(back, np.maximum(plane(0, 1.23), plane(2, -0.20))),
        6,
    )
    vent = mask((668, 892), (1519, 953), (1519, 1145), (673, 1074))
    put(vent, 3.19 + 0.00026 * (y - 926) + 0.000024 * (x - 700), 7)
    put(mask((1427, 155), (1519, 162), (1519, 279), (1431, 272)), back, 7)
    tiles = mask(
        (0, 0), (750, 0), (754, 349), (636, 734), (645, 1130), (523, 1519), (0, 1519)
    )
    put(tiles, wall, 2)
    table = plane(1, -0.96)
    put(
        mask(
            (0, 373),
            (169, 129),
            (266, 0),
            (695, 0),
            (501, 431),
            (376, 725),
            (179, 1160),
            (0, 1149),
        ),
        table,
        8,
    )
    put(
        mask((695, 0), (710, 0), (514, 444), (387, 734), (191, 1193), (165, 1160)),
        table + 0.024,
        9,
    )
    lip = mask((0, 1147), (175, 1159), (194, 1188), (173, 1214), (0, 1200))
    put(lip, 1.04, 9)
    put(
        mask(
            (157, 0),
            (185, 0),
            (190, 61),
            (205, 88),
            (228, 103),
            (452, 107),
            (462, 120),
            (455, 137),
            (174, 134),
            (161, 106),
        ),
        table + 0.012,
        9,
    )
    put(
        mask((0, 674), (132, 681), (143, 692), (135, 715), (107, 725), (0, 721)),
        table - 0.012,
        9,
    )
    # Small foreground items outlined from the left exposure
    put(mask((705, 0), (730, 0), (704, 81), (675, 84)), 1.84, 10)
    put(
        mask(
            (611, 195),
            (638, 151),
            (656, 179),
            (665, 272),
            (683, 326),
            (669, 349),
            (685, 758),
            (675, 765),
            (382, 740),
            (398, 702),
        ),
        1.74 + 0.00050 * (x - 575),
        10,
    )
    put(
        mask(
            (558, 337),
            (593, 266),
            (612, 237),
            (617, 418),
            (632, 673),
            (618, 740),
            (425, 737),
            (423, 632),
        ),
        1.737 + 0.00007 * (x - 545),
        10,
    )
    put(
        mask(
            (449, 594),
            (492, 471),
            (565, 448),
            (569, 553),
            (578, 692),
            (561, 700),
            (445, 697),
        ),
        1.684 + 0.0001 * (x - 500),
        11,
    )
    put(
        mask(
            (611, 237),
            (646, 158),
            (658, 200),
            (667, 284),
            (684, 321),
            (663, 383),
            (619, 422),
        ),
        1.687 + 0.0004 * (x - 610),
        10,
    )
    put(
        mask(
            (514, 437),
            (566, 436),
            (566, 479),
            (550, 505),
            (550, 543),
            (589, 566),
            (588, 576),
            (554, 586),
            (547, 592),
            (522, 579),
            (511, 539),
            (517, 514),
            (499, 481),
        ),
        1.533 + 0.0001 * (y - 500),
        12,
    )
    put(
        mask((390, 732), (435, 614), (449, 626), (454, 721), (437, 737), (400, 739)),
        1.412,
        10,
    )
    put(
        mask((300, 691), (338, 676), (382, 723), (375, 791), (338, 803), (294, 759)),
        1.173 + 0.00026 * (y - 730),
        13,
    )
    put(
        mask(
            (341, 796),
            (377, 789),
            (371, 836),
            (353, 861),
            (361, 909),
            (340, 921),
            (328, 906),
            (342, 869),
            (335, 837),
        ),
        1.19,
        13,
    )
    put(
        mask(
            (189, 1197),
            (228, 1135),
            (271, 1135),
            (298, 1159),
            (298, 1175),
            (339, 1201),
            (361, 1263),
            (399, 1286),
            (417, 1335),
            (399, 1356),
            (355, 1334),
            (312, 1386),
            (271, 1414),
            (217, 1421),
            (163, 1395),
            (121, 1434),
            (108, 1410),
            (104, 1382),
            (69, 1365),
            (0, 1416),
            (0, 1350),
            (29, 1349),
            (16, 1281),
            (50, 1202),
            (163, 1211),
        ),
        1.092 + 0.00022 * (x - 180) + 0.00010 * (y - 1275),
        14,
    )
    put(
        mask(
            (47, 1204),
            (159, 1212),
            (192, 1246),
            (190, 1315),
            (155, 1360),
            (182, 1385),
            (147, 1401),
            (104, 1375),
            (101, 1355),
            (53, 1364),
            (0, 1400),
            (0, 1355),
            (35, 1340),
            (16, 1283),
        ),
        1.055,
        14,
    )
    transfer_manual_priors((id >= 10) | (lip & (id == 9)) | (vent & (id == 7)))
    sg = stereo()
    # Reject stereo mismatches by agreement with surfaces. Check neighbourhood support as well.
    tol = np.select(
        [id == 2, id == 7, id == 8, id >= 10],
        [0.080, 0.090, 0.045, 0.075],
        default=0.105,
    )
    ok = (sg > 0) & (abs(z - sg) < tol)
    avg = lambda v: c.boxFilter(v.astype("float32"), -1, (7, 7))
    counts = avg(ok)
    zs = avg(sg * ok) / np.maximum(counts, 0.001)
    ok &= (counts > 0.42) & (abs(sg - zs) < 0.035)
    ok &= (id != 14) | (x > 340)
    z = np.where(ok, 0.70 * zs + 0.30 * z, z)
    srcmap = np.where(
        ok, 1, np.where(id == 2, 2, np.where((id <= 8) & (id != 7), 3, 4))
    ).astype(np.uint8)

d = z * np.sqrt(1 + a * a + b * b)
for file, data in [("Z_mm", z), ("distance_mm", d)]:
    if not (data.min() > 0 and data.max() < 65.535):
        raise ValueError(f"Invalid {file} range for uint16 millimetres")
    (out / (file + ".png")).write_bytes(
        c.imencode(".png", np.rint(data * 1000).astype("uint16"))[1]
    )
(out / "source.png").write_bytes(c.imencode(".png", srcmap)[1])
np.savez_compressed(
    out / "points.npz",
    xyz_m=np.stack((a * z, b * z, z), axis=-1).astype("float32"),
    distance_m=d.astype("float32"),
    source=srcmap,
    K_left=K,
    K_right=J,
    right_center_m=C,
    R_left_to_right=rot,
    radial_inverse_px1e3=p[6:10].reshape(2, 2),
)

meta = {
    "mode": args.mode,
    "size": [n, n],
    "f": float(f),
    "cx": float(p[2]),
    "cy": float(p[3]),
    "k": p[6:8].tolist(),
    "right": C.tolist(),
    "coverage": float(ok.mean()),
    "module": MODULE,
    "horizontal_fov_deg": float(
        np.degrees(np.arctan(p[2] / f) + np.arctan((n - p[2]) / f))
    ),
    "diagonal_fov_deg_centered": float(np.degrees(2 * np.arctan(n / np.sqrt(2) / f))),
}
if args.mode == "adaptive":
    meta.update(display_info(z, d, srcmap))
    meta["relative_model"] = "Depth Anything V2 Small"
    meta["source_codes"] = [
        "invalid",
        "stereo_supported",
        "local_completion",
        "relative_estimate",
    ]
(out / "camera.json").write_text(json.dumps(meta, indent=2))
print(meta, z.min(), z.max())


def write_viewer():
    # Canvas reads RGB as high byte, low byte, source. OpenCV expects BGR.
    mm = np.rint(z * 1000).astype(np.uint16)
    packed = np.dstack((srcmap, mm % 256, mm // 256)).astype(np.uint8)
    html = (ROOT / "viewer.template.html").read_text(encoding="utf-8")
    pair_bytes = args.pair.read_bytes()
    if pair_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        html = html.replace(
            "data:image/jpeg;base64,__JPG__", "data:image/png;base64,__JPG__"
        )
    replacements = {
        "__CAM__": json.dumps(meta),
        "__COVERAGE__": f"{ok.mean():.1%}",
        "__FOCAL__": f"{f:.0f}",
        "__BASELINE__": f"{MODULE['baseline_mm']:g}",
        "__JPG__": base64.b64encode(pair_bytes).decode(),
        "__DEPTH__": base64.b64encode(c.imencode(".png", packed)[1]).decode(),
    }
    for tag, value in replacements.items():
        html = html.replace(tag, value)
    (out / "viewer.html").write_text(html, encoding="utf-8")


write_viewer()
