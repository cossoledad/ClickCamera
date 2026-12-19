"""Exercise the same HTTP upload and downloads as the browser."""

import json
import threading
import unittest
from http.client import HTTPConnection

import cv2
import numpy as np

from adaptive import InsufficientStereo, estimate
from demo import ROOT, DemoServer


class UploadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = DemoServer(0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)

    def request(self, path, body=None):
        client = HTTPConnection(*self.server.server_address, timeout=120)
        try:
            client.request(
                "GET" if body is None else "POST",
                path,
                body,
                {"Origin": self.server.url},
            )
            response = client.getresponse()
            return response.status, response.read()
        finally:
            client.close()

    def test_upload_uses_current_pair(self):
        status, path = self.request(
            "/compute", (ROOT / "scene/reference.jpg").read_bytes()
        )
        self.assertEqual(status, 200)
        path = path.decode()
        status, page = self.request(path)
        self.assertEqual(status, 200)
        self.assertIn(b'id="upload"', page)
        for name in ("Z_mm.png", "distance_mm.png", "source.png"):
            with self.subTest(name=name):
                status, data = self.request(f"{path}/{name}")
                self.assertEqual(status, 200)
                image = cv2.imdecode(np.frombuffer(data, np.uint8), -1)
                self.assertEqual(image.shape, (1520, 1520))
                self.assertNotEqual(data, (ROOT / "depth_result" / name).read_bytes())
                if name == "source.png":
                    self.assertTrue(set(np.unique(image)) <= {1, 2, 3})
                else:
                    self.assertEqual(image.dtype, np.uint16)
                    self.assertGreater(image.min(), 0)
        _, meta = self.request(path + "/camera.json")
        self.assertEqual(json.loads(meta)["module"]["baseline_mm"], 120)
        self.assertEqual(json.loads(meta)["mode"], "adaptive")
        self.assertGreater(json.loads(meta)["coverage"], 0.01)

    def test_reject_bad_upload(self):
        self.assertEqual(self.request("/compute", b"not an image")[0], 400)
        status, message = self.request(
            "/compute", (ROOT / "depth_result/Z_mm.png").read_bytes()
        )
        self.assertEqual(status, 400)
        self.assertIn(b"3040", message)


class StereoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with np.load(ROOT / "depth_result/points.npz") as points:
            cls.geometry = tuple(
                points[key]
                for key in ("K_left", "K_right", "right_center_m", "R_left_to_right")
            )

    def test_empty_pair_does_not_produce_room(self):
        blank = np.zeros((1520, 1520, 3), np.uint8)
        with self.assertRaises(InsufficientStereo):
            estimate((blank, blank), *self.geometry)

    def test_metric_scale_tracks_disparity(self):
        # Keep the left image identical. Only parallax in the right image changes.
        k, j, center, rotation = self.geometry
        texture = np.random.default_rng(47).integers(
            0, 256, (380, 380, 3), dtype=np.uint8
        )
        left = cv2.resize(texture, (1520, 1520))
        for metres in (1.4, 5.7):
            with self.subTest(metres=metres):
                projection = (
                    j
                    @ rotation
                    @ (np.eye(3) - np.outer(center, [0, 0, 1]) / metres)
                    @ np.linalg.inv(k)
                )
                right = cv2.warpPerspective(left, projection, (1520, 1520))
                z, source = estimate((left, right), *self.geometry)
                self.assertGreater((source == 1).mean(), 0.25)
                self.assertLess(np.percentile(abs(z - metres), 95), metres * 0.05)


if __name__ == "__main__":
    unittest.main()
