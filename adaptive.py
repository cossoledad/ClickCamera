"""Scene-independent stereo depth for the 3040 x 1520 ClickCamera pair."""

import cv2 as cv
import numpy as np


def remap(src, u, v, how=cv.INTER_LINEAR):
    return cv.remap(src, u.astype("float32"), v.astype("float32"), how)


def rectify(pair, K, J, C, R, scale=0.5):
    h, w = pair[0].shape[:2]
    u = C / np.linalg.norm(C)
    v = np.cross([0, 0, 1], u)
    v /= np.linalg.norm(v)
    D = np.stack((u, v, np.cross(u, v)))
    f = K[0, 0] * scale
    A = np.array([[f, 0, w * 0.5 * scale], [0, f, h * 0.5 * scale], [0, 0, 1]])
    Hl = A @ D @ np.linalg.inv(K)
    Hr = A @ D @ R.T @ np.linalg.inv(J)

    def warp(im, H):
        return cv.warpPerspective(im, H, (round(w * scale), round(h * scale)))

    return warp(pair[0], Hl), warp(pair[1], Hr), Hl


def run_sgbm(l, r, d0, dn):
    matcher = cv.StereoSGBM_create(
        minDisparity=d0,
        numDisparities=dn,
        blockSize=5,
        P1=200,
        P2=1300,
        disp12MaxDiff=2,
        preFilterCap=31,
        uniquenessRatio=10,
        speckleWindowSize=60,
        speckleRange=2,
        mode=cv.STEREO_SGBM_MODE_SGBM_3WAY,
    )

    def disp(a, b):
        a, b = [
            cv.copyMakeBorder(g, 0, 0, dn + d0, 0, cv.BORDER_REPLICATE) for g in (a, b)
        ]
        return matcher.compute(a, b)[:, dn + d0 :].astype("float32") / 16

    return disp(l, r), disp(r[:, ::-1], l[:, ::-1])[:, ::-1]


def relative(left):
    import onnxruntime as ort

    from prepare_model import model_path

    cfg = ort.SessionOptions()
    cfg.intra_op_num_threads = 6
    session = ort.InferenceSession(
        str(model_path()), cfg, providers=["CPUExecutionProvider"]
    )
    rgb = cv.resize(left, (518, 518), interpolation=cv.INTER_CUBIC)[
        :, :, ::-1
    ] / np.float32(255)
    data = (rgb - np.float32([0.485, 0.456, 0.406])) / np.float32([0.229, 0.224, 0.225])
    result = session.run(
        None,
        {
            session.get_inputs()[0].name: np.ascontiguousarray(
                data.transpose(2, 0, 1)[None]
            )
        },
    )[0]
    return cv.resize(result.squeeze(), (760, 760), interpolation=cv.INTER_CUBIC)


def alignment(l, r):
    """Robust residual vertical disparity fit on the 760 px rectified grid.
    Variations with disparity model a small residual tilt of the baseline.
    Use it only if it improves the median error. Horizontal positions are untouched.
    """
    from scipy.optimize import least_squares

    sift = cv.SIFT_create(contrastThreshold=0.008)
    (a, b), (d, e) = [sift.detectAndCompute(im, None) for im in (l, r)]
    if b is None or e is None or len(e) < 2:
        return np.zeros(4)
    pairs = cv.BFMatcher().knnMatch(b, e, k=2)
    xy = np.array(
        [
            (a[p.queryIdx].pt, d[p.trainIdx].pt)
            for p, q in pairs
            if p.distance < 0.81 * q.distance
        ]
    )
    if len(xy) < 14:
        return np.zeros(4)
    x, y = xy[:, 0].T
    dx, dy = (xy[:, 0] - xy[:, 1]).T
    good = (dx > 20) & (abs(dy) < 12)
    A = np.stack(
        [x * 0 + 1, (x - 380) / 380, (y - 380) / 380, (dx - 70) / 100], axis=1
    )[good]
    Y = dy[good]
    if len(Y) < 14:
        return np.zeros(4)
    p = least_squares(
        lambda p: np.r_[A @ p - Y, p / 0.65],
        np.zeros(4),
        loss="cauchy",
        f_scale=0.8,
        bounds=(-3.5, 3.5),
    ).x
    if np.median(abs(A @ p - Y)) > min(1.6, np.median(abs(Y)) * 0.95):
        return np.zeros(4)
    return p


def corrected(l, r, p):
    h, w = l.shape[:2]
    y, x = np.indices((h, w), dtype="float32")
    a, b, c, d = p
    offset = d * (x - 380) / 100
    lp = remap(l, x, y + offset)
    rp = remap(
        r, x, y + offset - a - b * (x - 380) / 380 - c * (y - 380) / 380 + 0.70 * d
    )
    return lp, rp, offset


def anchors(l, r):
    """Validate disparity by reverse matching, texture and local correlation."""
    h, w = l.shape[:2]
    y, x = np.indices((h, w), dtype="float32")
    clahe = cv.createCLAHE(2, (10, 10))
    a, b = [clahe.apply(cv.cvtColor(g, cv.COLOR_BGR2GRAY)) for g in (l, r)]
    dl, dr = run_sgbm(a, b, 23, 528)
    right_d = remap(dr, x - dl, y)
    box = lambda g: cv.boxFilter(g, -1, (11, 11))
    t = a.astype("float32")
    tr = remap(b, x - dl, y).astype("float32")
    vt = box(t * t) - box(t) ** 2
    vr = box(tr * tr) - box(tr) ** 2
    corr = (box(t * tr) - box(t) * box(tr)) / np.sqrt(np.maximum(vt * vr, 1))
    ok = (
        (dl > 23) & (abs(dl - right_d) < 1.6) & (x - dl > 7) & (vt > 20) & (corr > 0.66)
    )
    return dl, ok, corr


def calibrate(m, z, score):
    """Map relative inverse depth to log metres independently for each pair.
    Bin medians and MAD suppress repeated textures and stereo outliers.
    Isotonic regression preserves ordering, even with sparse foreground support.
    """
    from scipy.ndimage import gaussian_filter1d
    from scipy.optimize import isotonic_regression, least_squares

    lo, hi = np.percentile(m, [0.05, 99.95])
    norm = np.clip((m - lo) / max(hi - lo, 1e-5), 0, 1)
    # Ignore isolated disparities and pixels near invalid matching borders.
    count = cv.boxFilter((z > 0).astype("float32"), -1, (7, 7))
    valid = (z > 0) & (count > 0.22) & (score > 0.7)
    if valid.sum() < 250:
        raise InsufficientStereo("Too few consistent stereo matches")
    levels = norm[valid]
    target = np.log(z[valid])
    bins = 24
    centers = []
    medians = []
    weights = []
    bin_index = np.minimum((levels * bins).astype(int), bins - 1)
    for j in range(bins):
        sel = bin_index == j
        if sel.sum() < 65:
            continue
        t = target[sel]
        median = np.median(t)
        mad = np.median(abs(t - median))
        if mad > 0.18:
            continue
        centers.append(np.median(levels[sel]))
        medians.append(median)
        weights.append(min(10, np.sqrt(len(t) / 100)) / (0.03 + mad))
    if len(weights) < 2:
        return np.full_like(m, np.median(target)), norm, valid
    centers = np.array(centers)
    initial = isotonic_regression(medians, weights=weights, increasing=False).x
    # Penalise abrupt slope changes across sparsely observed depth intervals.
    # The robust data term limits the effect of reflections and overlapping objects.
    grid = np.linspace(centers[0], centers[-1], bins)

    def residual(q):
        diff = np.interp(centers, grid, q) - medians
        robust = diff * np.sqrt(2 / (1 + np.sqrt(1 + (diff / 0.05) ** 2)))
        return np.r_[robust * np.sqrt(np.array(weights) / 40), np.diff(q, 2) * 3]

    regularized = least_squares(residual, np.interp(grid, centers, initial)).x
    fitted = isotonic_regression(regularized, increasing=False).x
    centers = grid
    # Continuous monotonic mapping in log-depth. Limit extrapolation.
    knots = np.linspace(0, 1, 401)
    curve = np.interp(knots, centers, fitted)
    slope = np.clip(
        (fitted[0] - fitted[-1]) / max(0.35, centers[-1] - centers[0]), 0, 1.0
    )
    curve += slope * np.clip(centers[0] - knots, 0, 0.15) - slope * np.clip(
        knots - centers[-1], 0, 0.15
    )
    curve = gaussian_filter1d(curve, 12, mode="nearest")
    return np.interp(norm, knots, curve).astype("float32"), norm, valid


def fuse(m, z, score):
    from scipy.ndimage import gaussian_filter, map_coordinates

    model, norm, valid = calibrate(m, z, score)
    diff = np.log(np.maximum(z, 0.01)) - model
    good = valid & (abs(diff) < 0.21)
    if good.sum() < 200:
        raise InsufficientStereo("Too few consistent stereo matches")
    # Smooth the stereo correction only across nearby points at similar relative depth.
    y, x = np.indices(norm.shape, dtype="float32")
    coord = np.stack((y / 10, x / 10, norm * 48))
    shape = tuple(np.ceil(coord.max(axis=(1, 2))).astype(int) + 1)
    ix = tuple(np.rint(coord[:, good]).astype("int32"))
    w = score[good] ** 2 / (1 + (diff[good] / 0.095) ** 2)

    def smooth(vals):
        grid = np.zeros(shape, np.float32)
        np.add.at(grid, ix, vals)
        grid = gaussian_filter(grid, sigma=(3.5, 3.5, 1.8), mode="constant")
        return map_coordinates(grid, coord, order=1)

    weight = smooth(w)
    delta = smooth(w * diff[good]) / (weight + 0.45)
    depth = np.exp(model + delta)
    source = np.where(good, 1, np.where(weight > 0.7, 2, 3)).astype("uint8")
    return depth, source


class InsufficientStereo(ValueError):
    """No credible metric scale. Do not silently substitute the reference room."""


def stereo_depth(pair, K, J, C, R):
    scale = 0.5
    left, right, H = rectify(pair, K, J, C, R, scale)
    y, x = np.indices(left.shape[:2], dtype=np.float32)
    disp = np.zeros_like(x)
    score = np.zeros_like(x)
    params = alignment(left, right)
    # Keep both hypotheses for occlusions and very close objects. Use the
    # best accepted patch correlation, never an average across a depth edge.
    variants = [np.zeros(4)]
    if np.any(params):
        variants.append(params)
    for par in variants:
        lp, rp, offset = corrected(left, right, par)
        d, valid, corr = anchors(lp, rp)
        confidence = remap(
            np.where(valid, np.clip(corr, 0, 1), 0), x, y - offset, cv.INTER_NEAREST
        )
        better = confidence > score
        score[better] = confidence[better]
        disp[better] = remap(d, x, y - offset, cv.INTER_NEAREST)[better]
    # Back-project into original left pixels. D[2] converts the original
    # axial depth to the rectified optical-axis component.
    transform = H @ np.diag([1 / scale, 1 / scale, 1.0])

    def original(field):
        return cv.warpPerspective(
            field,
            transform,
            (left.shape[1], left.shape[0]),
            flags=cv.INTER_NEAREST | cv.WARP_INVERSE_MAP,
        )

    factor = transform[2, 0] * x + transform[2, 1] * y + transform[2, 2]
    disp = original(disp)
    depth = np.divide(
        K[0, 0] * scale * np.linalg.norm(C),
        disp * factor,
        out=np.zeros_like(x),
        where=disp > 0,
    )
    return depth, original(score)


def estimate(pair, K, J, C, R):
    z, score = stereo_depth(pair, K, J, C, R)
    if np.count_nonzero(score) < 250:
        raise InsufficientStereo("No reliable stereo scale")
    mono = relative(pair[0])
    depth, source = fuse(mono, z, score)
    size = pair[0].shape[1::-1]
    return cv.resize(depth, size, interpolation=cv.INTER_LINEAR), cv.resize(
        source, size, interpolation=cv.INTER_NEAREST
    )


def display_info(z, d, source):
    """Pick readable colour bounds and spatially separated samples for this image."""
    minimum = max(0.1, np.floor(np.percentile(z, 0.1) * 10) / 10)
    maximum = max(minimum + 0.5, np.ceil(np.percentile(d, 99.9) * 10) / 10)
    step = 10
    depth = z[::step, ::step]
    valid = source[::step, ::step] == 1
    safe = cv.erode(valid.astype("uint8"), np.ones((3, 3), np.uint8))
    # Avoid placing automatic probes on transition pixels between objects.
    spread = cv.morphologyEx(depth, cv.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    v, u = np.indices(depth.shape)
    border = np.minimum.reduce([u, v, depth.shape[1] - 1 - u, depth.shape[0] - 1 - v])
    available = border >= 7
    samples = []
    target = np.percentile(depth, [2, 98])
    targets = np.linspace(*target, 5)
    labels = ["近景", "中近景", "中景", "中远景", "远景"]
    points = []
    for i, t in enumerate(targets):
        cost = (
            abs(depth - t) / max(0.1, target[1] - target[0])
            - 0.08 * valid
            - 0.04 * safe
            - 0.001 * np.minimum(border, 30)
            + np.minimum(0.4, 2 * spread / depth)
            + 0.035
            * sum(
                np.exp(-((u - col) ** 2 + (v - row) ** 2) / 1500) for row, col in points
            )
        )
        row, col = np.unravel_index(
            np.argmin(np.where(available, cost, np.inf)), depth.shape
        )
        points.append((row, col))
        available &= (v - row) ** 2 + (u - col) ** 2 > 22**2
    for i, (row, col) in enumerate(sorted(points, key=lambda ij: depth[ij])):
        samples.append([chr(65 + i), labels[i], int(col * step), int(row * step)])
    return {
        "range_m": [round(float(minimum), 1), round(float(maximum), 1)],
        "samples": samples,
    }
