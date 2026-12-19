"""Experimental QDQ conversion for QCS6490 attention. Keep original data and graph intact."""
from pathlib import Path
import argparse
import numpy as np
import onnx
from onnx import helper, numpy_helper

parser = argparse.ArgumentParser()
parser.add_argument("model", type=Path)
parser.add_argument("--both", action="store_true")
args = parser.parse_args()
model = onnx.load(args.model, load_external_data=False)
g = model.graph
const = {i.name: i for i in g.initializer}
prev = {o: n for n in g.node for o in n.output}
nodes = []
changed = 0
for n in g.node:
    if n.op_type == "MatMul" and prev[n.input[1]].input[0] in prev:
        for idx in ([0, 1] if args.both else [1]):
            data = n.input[idx]
            dq = prev[data]
            assert dq.op_type == "DequantizeLinear"
            def scalar(name):
                return numpy_helper.to_array(const[name], base_dir=str(args.model.parent)).item()
            scale, zero = map(scalar, dq.input[1:])
            tag = data + "_v68"
            params = [tag + "_s", tag + "_z"]
            for name, a in zip(params, [np.float32(scale * 257), np.uint8(round(zero / 257))]):
                g.initializer.append(numpy_helper.from_array(np.asarray(a), name))
            nodes.append(helper.make_node("QuantizeLinear", [data, *params], [tag + "_q"], name=tag+"_quant"))
            nodes.append(helper.make_node("DequantizeLinear", [tag + "_q", *params], [tag], name=tag+"_dequant"))
            n.input[idx] = tag
        changed += 1
    nodes.append(n)
assert changed == 24
del g.node[:]
g.node.extend(nodes)
out = args.model.with_name("both.onnx" if args.both else "rhs.onnx")
onnx.save(model, out)
onnx.checker.check_model(str(out))
print(out)
