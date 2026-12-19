# Python 网页 Demo

1. 首次按[安装与复算](#安装与复算)准备 Python 环境和模型。在项目根目录打开 VS Code，选择 **ClickCamera · 双目深度 Demo**，按 **F5**。首页展示原固定场景的示例。
2. 上传或拖入一张 **3040 × 1520** 的左右并排 JPG 或 PNG，最大 24 MB。每幅 1520 × 1520，左镜头在左。新上传的图片自动使用通用模式。
3. 移动鼠标查看 XYZ 和距离，单击锁定。图层可切换直线距离 D、光轴深度 Z 或估算来源。每张照片的色标自动调整，跨图比较请看米数。
4. 在「下载结果」保存彩色图、16 位毫米 PNG、三维坐标或离线查看器。数值文件以左光心为原点。本机服务只保留最近一次成功上传的结果，下一次上传或 Shift+F5 停止服务前请保存。

## 通用模式

- 用[相机参数](../scene/fit.json)校正左右图，按当前特征点微调垂直对齐。SGBM 双向匹配后，用左右一致性、纹理和局部相关性剔除异常点。校正后的深度为焦距像素数乘以 0.120 m，再除以视差像素数。
- 本地运行 [Depth Anything V2 Small](https://huggingface.co/onnx-community/depth-anything-v2-small) 估计左图的相对远近。用本图的双目匹配点拟合平滑的单调曲线，换算到米。按空间位置和相对深度平滑修正，尽量保留物体边界。没有固定距离补偿，也不套用原房间轮廓。
- `source.png` 中 1 为双目支持，2 为邻域补全，3 为模型推算。后两类适合观察大概距离。白墙、透明或反光物体、遮挡和只出现在一个镜头里的区域误差可能较大。匹配不足时会提示重新拍摄。
- 读取 `points.npz` 中的 `xyz_m[v, u]` 和 `distance_m[v, u]`，单位为米。左上角为 (0, 0)，X 向右，Y 向下，Z 向前。D 为到光心的直线距离。

## 安装与复算

安装 Python 3.12 和推荐的 VS Code 扩展，在 Windows 项目根目录执行以下命令。首次准备模型需联网下载约 99 MB 的 ONNX 文件并核验 SHA-256。计算时不联网，图片留在本机。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe prepare_model.py
.\.venv\Scripts\python.exe demo.py
```

命令行传入文件即使用通用模式，输出目录可自定。

```powershell
.\.venv\Scripts\python.exe reconstruct.py scene/bed.jpg --out reconstruction
.\.venv\Scripts\python.exe -m unittest test_demo
.\.venv\Scripts\python.exe results/verify.py
.\.venv\Scripts\python.exe verify_scene.py
```

原来的[固定场景结果](../depth_result/viewer.html)和[说明](fixed-scene.md)仍保留。无参数运行 `reconstruct.py` 可复算原场景。仅在复现同一机位和布局时使用 `--mode fixed`。仅对原砖墙参考图使用 `--refit`。运行 `verify_scene.py` 可检查固定场景回归。
