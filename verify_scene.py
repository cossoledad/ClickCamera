"""Numerical regression checks for the fixed reference pair, not a range accuracy test."""

import base64
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent


def verify(folder):
    with np.load(folder / "points.npz") as points:
        xyz = points["xyz_m"]
        distance = points["distance_m"]
        source = points["source"]
        np.testing.assert_allclose(
            np.linalg.norm(points["right_center_m"]), 0.120, atol=1e-12, rtol=0
        )
        np.testing.assert_array_equal(points["radial_inverse_px1e3"], np.zeros((2, 2)))
        np.testing.assert_allclose(distance, np.linalg.norm(xyz, axis=-1), atol=1e-6)
        np.testing.assert_array_equal(np.unique(source), [1, 2, 3, 4])
        u, v = np.meshgrid(np.arange(1520), np.arange(1520))
        k = points["K_left"]
        for axis, pixels in enumerate((u, v)):
            projected = xyz[..., axis] / xyz[..., 2] * k[axis, axis] + k[axis, 2]
            np.testing.assert_allclose(projected, pixels, rtol=0, atol=0.001)
        for name, values in (("Z_mm", xyz[..., 2]), ("distance_mm", distance)):
            data = cv2.imdecode(
                np.frombuffer((folder / f"{name}.png").read_bytes(), np.uint8), -1
            )
            assert data.dtype == np.uint16
            np.testing.assert_allclose(data, values * 1000, atol=0.501, rtol=0)
        html = (folder / "viewer.html").read_text(encoding="utf-8")
        packed = re.search(r"data:image/png;base64,([^']+)'", html).group(1)
        img = cv2.imdecode(np.frombuffer(base64.b64decode(packed), np.uint8), 1)
        np.testing.assert_array_equal(img[..., 0], source)
        mm = img[..., 2].astype(np.uint16) * 256 + img[..., 1]
        np.testing.assert_allclose(mm, xyz[..., 2] * 1000, atol=0.501, rtol=0)


if __name__ == "__main__":
    verify(ROOT / "depth_result")
    with TemporaryDirectory() as tmp:
        for mode, flags in (("fixed", []), ("refit", ["--refit"])):
            out = Path(tmp) / mode
            subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "reconstruct.py"),
                    *flags,
                    "--out",
                    str(out),
                ],
                check=True,
            )
            verify(out)
            with (
                np.load(ROOT / "depth_result" / "points.npz") as ref,
                np.load(out / "points.npz") as result,
            ):
                for key in ref.files:
                    np.testing.assert_allclose(
                        ref[key],
                        result[key],
                        atol=1e-5,
                        rtol=1e-6,
                        err_msg=f"{mode} / {key}",
                    )
    print("Reference, fixed geometry and refit agree.")
