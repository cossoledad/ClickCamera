"""Run the quantized model on Q6A and verify EP placement in the ORT trace."""
import argparse
import json
from collections import Counter
from pathlib import Path
from time import perf_counter

import numpy as np
import onnxruntime as ort
import onnxruntime_qnn as qnn


def params(info):
    q = info["quantization_parameters"]
    return q["scale"], q.get("zero_point", 0)


class Htp:
    def __init__(self, variant="rhs", cache=False, profile=True):
        root = Path("depth_anything_v2-onnx-w8a16")
        meta = json.loads((root / "metadata.json").read_text())["model_files"][0]
        self.input = params(meta["inputs"][0])
        self.output = params(meta["outputs"][0])
        model = root / meta["filename"]
        if variant != "htp":
            model = model.with_name(variant + ".onnx")
        ort.register_execution_provider_library(qnn.get_ep_name(), qnn.get_library_path())
        dev = next(d for d in ort.get_ep_devices() if d.ep_name == qnn.get_ep_name())
        opt = ort.SessionOptions()
        opt.enable_profiling = profile
        opt.intra_op_num_threads = 4
        opt.add_session_config_entry("session.intra_op.allow_spinning", "0")
        if variant == "rhs":
            opt.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
        if cache:
            compiled = model.with_name(model.stem + "_ctx.onnx")
            if compiled.exists():
                model = compiled
            else:
                opt.add_session_config_entry("ep.context_enable", "1")
                opt.add_session_config_entry("ep.context_embed_mode", "1")
                opt.add_session_config_entry("ep.context_file_path", str(compiled))
        print("model", model, flush=True)
        opt.add_provider_for_devices([dev], {"backend_path": qnn.get_qnn_htp_path(),
                                            "htp_performance_mode": "burst"})
        start = perf_counter()
        self.session = ort.InferenceSession(str(model), opt)
        print("init_s", perf_counter() - start, self.session.get_providers(), flush=True)

    def encode(self, rgb):
        s, z = self.input
        x = np.clip(np.rint(rgb / s) + z, 0, 65535).astype(np.uint16)
        return np.ascontiguousarray(x.transpose(2, 0, 1)[None])

    def run(self, x):
        return self.session.run(None, {"image": x})[0]

    def decode(self, out):
        s, z = self.output
        return (out.astype(np.float32).squeeze() - z) * s

    def report(self):
        trace = Path(self.session.end_profiling())
        events = [e["args"] for e in json.loads(trace.read_text()) if e.get("args", {}).get("provider")]
        counts = Counter(e["provider"] for e in events)
        print("provider kernel counts (all runs)", counts)
        print("CPU ops", Counter(e.get("op_name") for e in events if e["provider"] == "CPUExecutionProvider"))
        if not counts[qnn.get_ep_name()]:
            raise RuntimeError("No QNN kernels executed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("variant", choices=["htp", "rhs", "both"], default="rhs", nargs="?")
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--cache", action="store_true")
    args = parser.parse_args()
    engine = Htp(args.variant, args.cache)
    x = engine.encode(np.fromfile("rgb.raw", np.float32).reshape(518, 518, 3))
    times = []
    for i in range(args.runs + 1):
        start = perf_counter()
        out = engine.run(x)
        ms = (perf_counter() - start) * 1000
        arr = engine.decode(out)
        print(i, "ms", round(ms, 2), arr.min(), arr.max(), flush=True)
        if i:
            times.append(ms)
    engine.report()
    print("median_ms", np.median(times), "p95_ms", np.percentile(times, 95))
    if np.ptp(arr) < 1e-6:
        raise RuntimeError("Invalid depth map")
    arr.tofile(args.variant + ".raw")
