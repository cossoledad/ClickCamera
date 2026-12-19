# Q6A 双目深度实测

[真机采集测试与复测步骤](capture.md) 使用 V4L2 读取 3040 × 1520 MJPEG 双目帧，可独立验证相机和解码速度。

**新实验**　[GPU 稀疏匹配与 NPU 并行](sparse.md) 已在板端 `~/clickcamera-q6a/sparse-test` 跑通，三组图中位耗时 115–124 ms。下文记录早期 SGBM 基线和 GPU 单项测试。

Radxa Dragon Q6A，QCS6490，Ubuntu 24.04.5 arm64，内核 7.0.11-7-qcom。使用普通用户的 FastRPC 和 Mesa Turnip。测试文件位于板上 `~/clickcamera-q6a`，不需要 sudo、系统安装或后台服务。现有 Win32 应用默认参数不变。

## 在板上复测

登录后执行以下命令。脚本相对自身目录解析文件名，其他目录的图片请传绝对路径。输入为 3040 × 1520 左右并排图片。

```bash
cd ~/clickcamera-q6a
./run.sh htp --runs 20
./run.sh gpu
taskset -c 4-7 ./run.sh depth --grid 380 --runs 5 --output results reference.jpg
./run.sh depth --grid 760 --runs 3 --compare --output baseline reference.jpg
```

`depth` 默认使用 760 网格。输出的 `*-z.npy` 为 1520 × 1520 float32 左相机光轴深度，单位米。加 `--compare` 时，在计时结束后用同一网格的匹配点和原始 CPU 模型再融合一遍，保存 `*-cpu.npy`。不同网格应指定不同输出目录。相同文件名会覆盖。单测 `htp`、`hybrid`、`cpu` 使用预生成的参考左图输入 rgb.raw，切换图片请用 `depth`。

## 实测结论

深度模型采用高通发布的 [Depth Anything V2 Small](https://huggingface.co/qualcomm/Depth-Anything-V2) 量化版本。与原项目浮点 ONNX 的文件和输入预处理不同。分辨率均为 518 × 518。以下时间在同一块板、同一参考左图上取得，排除首帧、加载和文件读写。样本较少，负载和调频会影响结果。

| 推理路径 | 中位数 | 证据 |
| --- | ---: | --- |
| 原 ONNX，CPU 大核 4 线程 | 1958 ms | 预热后 6 次，ort-clean.log |
| 高通 W8A16，QNN + CPU | 763 ms | 6 次，每帧 25 个 QNN 分区，24 个 MatMul 回 CPU，qnn.log |
| 调整注意力输入，纯 HTP | 87 ms | 20 次，P95 89 ms，含预热共 21 个 QNN 内核，0 个 CPU 内核，pure.log |
| 同上，载入编译缓存 | 83 ms | 10 次，初始化 0.37 秒，cache.log |

高通原版 W8A16 DLC 在 V68 上拒绝一个要求 V73 的 MatMul。通用量化 ONNX 可以回退到 CPU。[v68.py](../native/q6a/v68.py) 对 24 个动态注意力 MatMul 的右操作数插入 uint8 量化和反量化节点，量化步长按原范围换算，保留其余精度和权重。修改只适用于所测模型。两侧都改的实验在 100 秒内未完成初始化，不采用。

[qnn.py](../native/q6a/qnn.py) 的 rhs 路径禁止 CPU 回退，并通过 ORT profiler 统计实际执行内核。纯 HTP 指模型图的算子放置，输入准备、SIFT、SGBM 和融合仍在 CPU。模型编译首次约 18–20 秒。按 [ONNX Runtime QNN 文档](https://onnxruntime.ai/docs/execution-providers/QNN-ExecutionProvider.html) 缓存上下文后，复测初始化约 0.28–0.38 秒。更换板型、SDK、模型或量化参数后请重新生成对应的 rhs_ctx.onnx。

## 从已解码图片到浮点深度图

[probe.cpp](../native/q6a/probe.cpp) 复用项目 C++ 匹配与融合。[pipeline.py](../native/q6a/pipeline.py) 用 Python 调度 ONNX Runtime，C++ 双目匹配与 HTP 推理并行。耗时包含缩放、输入输出转换、双目计算和融合，排除模型启动、解码、着色、存盘、相机采集和显示。每图预热一次，760 和普通 380 各测三次，固定大核 380 测五次，表中为中位数。

| 图片 | 760 ms | 380 ms | 380 固定 CPU 4–7，ms | 760 差异 P95 | 380 差异 P95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 瓷砖 | 3534 | 615 | 545 | 2.2 cm | 13.6 cm |
| 衣柜 | 3720 | 787 | 637 | 2.9 cm | 8.9 cm |
| 门与杯子 | 3585 | 654 | 562 | 4.9 cm | 9.4 cm |

差异按相同照片、原始浮点 CPU 模型和 760 网格的 Z 作参照，对整幅图逐像素计算绝对差。表内差异取未绑定大核的对照测试，不代表实际测距误差。局部极值可达约 54 cm。380 网格降低 SGBM 图像尺寸与视差范围，映回 760 坐标后再融合。256 网格实测约 637–784 ms，瓷砖图差异 P95 增到 21.7 cm。建议保留 760 作为质量基准，优先用 380 固定大核验证交互延迟。

查看[早期测试日志](../results/q6a/baseline)与[三方案对比](results.md)。[compare.py](../native/q6a/compare.py) 用相同色标输出每个场景的对照 PNG 与毫米图。运行 `python native/q6a/compare.py native/build/q6-results`，输入文件命名为 `760-场景名-cpu.npy` 和 `网格-场景名-z.npy`，需从板端复测生成。

## GPU 范围

ncnn 1.0.20261020 的 Vulkan 整图推理及分段测试均出现 vkWaitForFences -4，未获得可用深度。Vulkan ICD 限为 freedreno，独立 [计算着色器](../native/q6a/cost.comp) 和 [驱动程序](../native/q6a/cost.cpp) 还检查集成 Adreno 设备，排除 llvmpipe。

实际参考图校正至 380 × 380，在 5 × 5 Census 描述子上搜索 11–282 像素视差，选最小汉明距离。11 次热运行的中位数为四大核 CPU 7.42 ms、GPU 3.30 ms，144400 个结果完全一致。计时包括 GPU 提交与等待，输入已在缓冲区内。没有计算描述子、双向校验或半全局代价聚合，未接入深度主流程。不能把这项速度用于估计完整 SGBM。

## 构建与迁移

需要 g++、pkg-config、OpenCV 4.6、Vulkan 开发库和 glslc。在新板上从仓库根目录执行以下命令，将源码、相机参数和样本放到同一新目录。使用已有板端目录时可以直接运行 `./run.sh build` 重新编译。仅 CPU 单测和 `--compare` 需要额外的浮点模型，由根目录的 `prepare_model.py` 准备后复制到同一目录。

```bash
mkdir -p native/build/q6a
cp native/q6a/*.{cpp,hpp,comp,py,sh,html} native/{depth.hpp,stereo.cpp,fusion.cpp} \
   scene/{fit.json,reference.jpg,bed.jpg,door.jpg} native/build/q6a/
cd native/build/q6a
```

板端 Python 3.12 从当前目录 py 加载 NumPy 2.2.6、onnxruntime 1.24.4 和 onnxruntime-qnn 2.9.0（自带 QAIRT 2.53）。参见 [Radxa NPU 检查说明](https://docs.radxa.com/en/dragon/q6a/app-dev/npu-dev/quick-example)。在同型新板重建可用以下步骤，模型转换需要额外安装 onnx，也可以留在开发机上完成。上传转换结果时保留同目录的原始 .data 和上级 metadata.json。

```bash
python3 -m pip install --target py numpy==2.2.6 onnxruntime==1.24.4 onnxruntime-qnn==2.9.0 onnx
curl -fL https://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/models/depth_anything_v2/releases/v0.70.0/depth_anything_v2-onnx-w8a16.zip -o qd.zip
echo '072a186bb149799d0966f7422c93ffdcd887818c98d5e54f8eccb57f14c7813c  qd.zip' | sha256sum -c -
unzip qd.zip
PYTHONPATH=py python3 v68.py depth_anything_v2-onnx-w8a16/depth_anything_v2_onnx/depth_anything_v2.onnx
bash run.sh build
bash run.sh depth --grid 380 --output results reference.jpg
```

单模型测试另需 rgb.raw，可从已有参考图生成。

```bash
PYTHONPATH=py python3 - <<'PY'
import ctypes as c
import numpy as np
lib = c.CDLL('./probe.so')
rgb = np.empty((518, 518, 3), dtype=np.float32)
assert lib.read_pair(b'reference.jpg') == 0
assert lib.resize_left(c.c_void_p(rgb.ctypes.data)) == 0
rgb.tofile('rgb.raw')
PY
```

辅助验证曾使用解包在测试目录内的 QAIRT 2.49 和系统 FastRPC 运行 MiDaS V2 W8A8，21 次平均 NetRun 6.18 ms，其中加速器执行约 5.16 ms。MiDaS 输入为 256 × 256，不参与以上深度图对比。已清理这套临时 SDK，保留 mid.profile。
