"""Project a known 120 mm rig through the real JPEG detection and ZIP reader."""
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import cv2 as cv
import numpy as np


def fixture(folder):
    tile = np.full((1200, 900), 255, np.uint8)
    for y, x in np.ndindex(10, 7):
        if (x+y) % 2 == 0:
            tile[100+y*100:200+y*100, 100+x*100:200+x*100] = 0
    src = np.float32([[0,0],[899,0],[899,1199],[0,1199]])
    world = np.column_stack(((src-[449.5,599.5])/4, np.zeros(4)))
    R = cv.Rodrigues(np.array([-.003, .015, -.002]))[0]
    C = np.array([119.98, 2., .5])
    rng = np.random.default_rng(17)
    for name, count, distance in [('train', 17, None), ('check', 1, 1600)]:
        with zipfile.ZipFile(folder/(name+'.zip'), 'w') as z:
            def add(i, data):
                z.writestr(f'{i:04}.jpg', data)
            for i in range(count):
                rot = cv.Rodrigues(rng.uniform(-.5, .5, 3))[0]
                center = rng.uniform([-55,-110,1550],[175,115,2250]) if not distance else [0,0,1600]
                pts = world @ rot.T + center
                pair = []
                for xyz, f, c in [(pts, 3890, [756,755]), ((pts-C) @ R.T, 3900, [764,766])]:
                    uv = f*xyz[:, :2]/xyz[:, 2:] + c
                    mat = cv.getPerspectiveTransform(src, np.float32(uv))
                    pair.append(cv.warpPerspective(tile, mat, (1520,1520), borderValue=155))
                data = cv.imencode('.jpg', cv.GaussianBlur(np.hstack(pair), (5,5), 1.2))[1].tobytes()
                add(i, data)
            if not distance:
                add(count, data)
                add(count+1, b'bad frame')
                count += 2
            z.writestr("session.json", json.dumps(dict(id=name, distance=distance, pattern=[6,9],
                       square_mm=25, frames=[dict(id=f'{i:04}') for i in range(count)])))


class SolverTest(unittest.TestCase):
    def test_vertical_only(self):
        from rectify import ROOT, solve_vertical
        with tempfile.TemporaryDirectory() as path:
            folder = Path(path)
            fixture(folder)
            base = ROOT/"scene/fit.json"
            report, profile = solve_vertical([folder/'train.zip', folder/'check.zip'], base)
            errors = report["all_pairs"]
            self.assertLess(errors["after_px"][1], errors["before_px"][1])
            self.assertEqual(len(profile.pop("rectified_vertical_px")), 4)
            self.assertEqual(profile, json.loads(base.read_bytes()))
            self.assertIn("check/0000", report["checks"])
            self.assertTrue(all(k.startswith("train/") for k in report["used"]))

    def test_end_to_end(self):
        from solve import solve
        with tempfile.TemporaryDirectory() as path:
            folder = Path(path)
            fixture(folder)
            report, fit = solve([folder/'train.zip', folder/'check.zip'], 25.)
            self.assertGreaterEqual(len(report["used"]), 12)
            self.assertAlmostEqual(report["baseline_mm"], 120, delta=2)
            self.assertAlmostEqual(fit["focal_left_and_right_minus_left_px"][0], 3890, delta=60)
            self.assertLess(abs(report["validation"][0]["new_error_mm"]), 18)
            self.assertFalse(any("check" in k for k in report["used"]))
            self.assertIn("duplicate", report["skipped"].values())


if __name__ == "__main__":
    unittest.main()
