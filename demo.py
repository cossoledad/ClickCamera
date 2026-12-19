"""Local upload UI for the ClickCamera stereo module."""

import argparse
import html
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ["OPENCV_IO_MAX_IMAGE_PIXELS"] = str(3040 * 1520)
import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent
LIMIT = 24 * 1024 * 1024
DOWNLOADS = {
    "viewer.html": "text/html; charset=utf-8",
    "Z_mm.png": "image/png",
    "distance_mm.png": "image/png",
    "source.png": "image/png",
    "points.npz": "application/octet-stream",
    "camera.json": "application/json",
}


def validate_pair(raw):
    try:
        image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_GRAYSCALE)
    except cv2.error:
        image = None
    if image is None or image.shape != (1520, 3040):
        raise ValueError("请上传 3040 × 1520 的左右并排双目原图，每幅为 1520 × 1520。")
    if np.array_equal(image[:, :1520], image[:, 1520:]):
        raise ValueError("左右图完全相同，无法估算视差。请上传两个镜头同时拍摄的原图。")


def reconstruct(raw):
    if raw.startswith(b"\xff\xd8\xff"):
        suffix = ".jpg"
    elif raw.startswith(b"\x89PNG\r\n\x1a\n"):
        suffix = ".png"
    else:
        raise ValueError("请选择 JPG 或 PNG 格式的双目图。")
    validate_pair(raw)
    from prepare_model import MODEL

    if not MODEL.exists():
        raise ValueError("缺少本地模型，请用项目 Python 运行 prepare_model.py 后重试。")
    # Keep the CLI as the single implementation of matching, filtering and completion.
    with tempfile.TemporaryDirectory(prefix="clickcamera-") as tmp:
        pair = Path(tmp) / ("pair" + suffix)
        pair.write_bytes(raw)
        run = subprocess.run(
            [
                sys.executable,
                str(ROOT / "reconstruct.py"),
                str(pair),
                "--mode",
                "adaptive",
                "--out",
                tmp,
            ],
            check=False,
            timeout=120,
            cwd=ROOT,
        )
        if run.returncode == 3:
            raise ValueError(
                "双目匹配点太少，无法确定实际距离。请检查左右顺序、光照和两镜头的重叠区域。"
            )
        run.check_returncode()
        files = {name: (Path(tmp) / name).read_bytes() for name in DOWNLOADS}
    coverage = json.loads(files["camera.json"])["coverage"]
    warning = ""
    if coverage < 0.03:
        warning = (
            "双目支持点较少，距离粗估的不确定性较大。可切换到「估算来源」查看各区域。"
        )
    return files, warning


class DemoServer(ThreadingHTTPServer):
    def __init__(self, port):
        super().__init__(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.busy = threading.Lock()
        self.latest = None


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body, mime="text/plain; charset=utf-8", download=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        if download:
            self.send_header(
                "Content-Disposition", f'attachment; filename="{download}"'
            )
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        return self.headers.get("Host") == self.server.url.split("//")[1]

    def do_GET(self):
        if not self.local():
            return self.reply(403, "仅支持本机访问")
        if self.path == "/favicon.ico":
            return self.reply(204, b"")
        key, _, name = self.path.strip("/").partition("/")
        if not key:
            key = "example"
        if name and name not in DOWNLOADS:
            return self.reply(404, "文件不存在")
        if key == "example":
            data = (ROOT / "depth_result" / (name or "viewer.html")).read_bytes()
            warning = ""
        else:
            result = self.server.latest
            if not result or key != result[0]:
                return self.reply(
                    404,
                    '<meta charset="utf-8"><a href="/">结果已失效，返回示例</a>',
                    DOWNLOADS["viewer.html"],
                )
            _, files, warning = result
            data = files[name or "viewer.html"]
        if name:
            return self.reply(200, data, DOWNLOADS[name], name)
        toolbar = (ROOT / "demo.html").read_text(encoding="utf-8")
        toolbar = toolbar.replace("__KEY__", key).replace(
            "__WARNING__", html.escape(warning)
        )
        page = data.decode("utf-8").replace("<main>", "<main>" + toolbar, 1)
        self.reply(200, page, DOWNLOADS["viewer.html"])

    def do_POST(self):
        if not self.local() or self.headers.get("Origin") != self.server.url:
            return self.reply(403, "请在本机 Demo 页面上传。")
        if self.path != "/compute":
            return self.reply(404, "接口不存在")
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or len(length) > 9 or not 0 < int(length) <= LIMIT:
            return self.reply(413, "请上传小于 24 MB 的非空图片。")
        if not self.server.busy.acquire(blocking=False):
            return self.reply(409, "正在处理另一张图片，请稍后重试。")
        try:
            self.connection.settimeout(30)
            raw = self.rfile.read(int(length))
            if len(raw) != int(length):
                return self.reply(400, "图片上传不完整，请重试。")
            files, warning = reconstruct(raw)
            key = secrets.token_hex(12)
            self.server.latest = (key, files, warning)
            self.reply(200, "/" + key)
        except ValueError as exc:
            self.reply(400, str(exc))
        except (TimeoutError, subprocess.TimeoutExpired):
            self.reply(408, "处理超时，请重新上传。")
        except (OSError, subprocess.CalledProcessError) as exc:
            print(exc, file=sys.stderr)
            self.reply(500, "计算失败，请查看 VS Code 终端中的错误信息。")
        finally:
            self.server.busy.release()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--port", type=int, default=0, help="0 selects an available local port"
    )
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    with DemoServer(args.port) as server:
        print(f"ClickCamera  {server.url}/", flush=True)
        if not args.no_browser:
            webbrowser.open(server.url + "/")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
