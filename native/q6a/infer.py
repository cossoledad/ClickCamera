"""Run in the Q6A test directory. Input is RGB NHWC float32 [0, 1]."""
import argparse
from pathlib import Path
from time import perf_counter
import numpy as np

parser = argparse.ArgumentParser()
parser.add_argument("backend", choices=["ort", "cpu", "vulkan", "vulkan32"])
parser.add_argument("--runs", type=int, default=5)
parser.add_argument("--threads", type=int, default=4)
parser.add_argument("--split", action="store_true")
parser.add_argument("--prefix", action="store_true", help="Run through first attention residual only")
args = parser.parse_args()
if args.prefix and (args.backend == "ort" or args.split):
    parser.error("--prefix requires ncnn and no --split")
rgb = np.fromfile("rgb.raw", np.float32).reshape(518, 518, 3)
image = (rgb - np.float32([.485, .456, .406])) / np.float32([.229, .224, .225])
x = np.ascontiguousarray(image.transpose(2, 0, 1))

def counters():
    for fd in Path("/proc/self/fdinfo").glob("*"):
        try:
            info = fd.read_text()
        except OSError:
            continue
        for line in info.splitlines():
            if line.startswith(("drm-driver:", "drm-engine-", "drm-cycles-")):
                print(line)

if args.backend == "ort":
    import onnxruntime as ort
    options = ort.SessionOptions()
    options.intra_op_num_threads = args.threads
    session = ort.InferenceSession("depth-anything-v2-small.onnx", options,
                                   providers=["CPUExecutionProvider"])
    def infer():
        return session.run(None, {"pixel_values": x[None]})[0].squeeze()
else:
    import ncnn
    net = ncnn.Net()
    net.opt.num_threads = args.threads
    if args.backend.startswith("vulkan"):
        if not ncnn.get_gpu_count() or "Adreno" not in ncnn.get_gpu_info(0).device_name():
            raise RuntimeError("Select the Adreno Vulkan ICD before running this test")
        net.set_vulkan_device(0)
        net.opt.use_vulkan_compute = True
    if args.backend == "vulkan32":
        net.opt.use_fp16_storage = False
        net.opt.use_fp16_packed = False
        net.opt.use_fp16_arithmetic = False
    if net.load_param("dav.ncnn.param") or net.load_model("dav.ncnn.bin"):
        raise RuntimeError("ncnn model load failed")
    print("Vulkan enabled", net.opt.use_vulkan_compute)
    checkpoints = [line.split()[4] for line in Path("dav.ncnn.param").read_text().splitlines()
                   if line.startswith("Split")]
    def infer():
        ex = net.create_extractor()
        if ex.input("in0", ncnn.Mat(x)):
            raise RuntimeError("ncnn input failed")
        if args.split:
            for name in checkpoints:
                rc, _ = ex.extract(name)
                if rc:
                    raise RuntimeError(f"ncnn failed at {name}: {rc}")
        rc, y = ex.extract("15" if args.prefix else "out0")
        if rc:
            raise RuntimeError(f"ncnn inference failed: {rc}")
        return np.array(y, copy=True).squeeze()

times = []
for i in range(args.runs + 1):
    start = perf_counter()
    y = infer()
    ms = (perf_counter() - start) * 1000
    if (not args.prefix and y.shape != (518, 518)) or not np.isfinite(y).all() or np.ptp(y) < 1e-5:
        raise ValueError(f"Invalid output {y.shape}")
    print(args.backend, i, round(ms, 2), "ms", y.min(), y.max(), flush=True)
    if i:
        times.append(ms)
    else:
        counters()
counters()
print("median_ms", np.median(times))
print("shape", y.shape)
y.astype(np.float32).tofile(args.backend + ("-prefix.raw" if args.prefix else ".raw"))
