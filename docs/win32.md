# ClickCamera · Win32 双目深度

Radxa Dragon Q6A 的独立验证、板端复测命令与实测延迟见 [Q6A NPU / GPU 验证](q6a.md)。

按下方步骤构建后运行 `native/build/Release/ClickCamera.exe`，保持同目录下的 DLL、ONNX 模型和 fit.json 不变。模型在后台加载一次，后续每张图独立估算。原生程序和测速工具均可离线运行，无需 Python 或浏览器。[界面截图与测试数据](../results/win32)

- 点击「选择双目图」、按 Ctrl+O 或拖入一张原始 3040 × 1520 左右并排 JPG / PNG。左镜头在左，单文件上限 64 MB。可直接把文件路径作为第一个命令行参数。
- 左侧显示左镜头画面，右侧显示光轴深度 Z。暖色近，冷色远，每张图自动调整色标。鼠标停在任一图上，可查看 Z 和到左光心的直线距离 D，单位为米。
- 按 F5 或「重新计算」重读同一文件。状态栏的总计从工作线程开始读图算到首次 GDI 绘制提交，包含解码、计算、着色、UI 调度及绘制，不含程序启动、等待用户选择、相机采集和显示器刷新。
- 使用原来的 120 mm 基线和拟合参数。改变焦距、裁切、分辨率或左右镜头顺序后应复核。白墙、遮挡、反光和透明区域可能依赖模型补全，画面平滑不代表距离准确。可靠匹配不足时程序提示失败。

## 构建与测试

在项目根目录的 PowerShell 中执行。需要 MSVC x64、Windows SDK、CMake 3.24 或更高版本。首次准备脚本会下载并校验 OpenCV 5.1.0、ONNX Runtime 1.24.4、OpenCV 匹配内核源码和 Depth Anything V2 Small 的 SHA-256。

```powershell
.\native\setup.ps1
cmake -S native -B native/build -A x64
cmake --build native/build --config Release --parallel
ctest --test-dir native/build -C Release --output-on-failure
```

VS Code 安装 Microsoft C/C++ 扩展后选择 **ClickCamera · Win32 深度 (Release)**，按 F5 自动配置和编译。测速建议直接运行 Release 程序。若要调试源代码，可用 RelWithDebInfo 配置编译。

## 复测每帧延迟

```powershell
.\native\build\Release\DepthBench.exe .\scene\reference.jpg 20 .\native\build\sample
```

参数依次为图片路径、预热后的重复次数、可选输出目录。输出目录下的 Z_mm.png 为 16 位毫米图，depth_color.png 为彩色深度图。保存发生在计时结束后。工具会覆盖指定目录内的这两个同名文件。

- load_ms 统计相机参数和 ONNX 会话初始化，read_decode_ms 统计文件读取、解码和检查。first 为独立的首次计算。后续每次复用已解码的输入和模型会话，重新计算所有匹配和推理结果。
- stereo_ms 与 mono_ms 同时运行。depth_ms 是从输入图像到完整 1520 × 1520 浮点 Z 的墙钟时间，已含 fuse_ms。total_ms 再计入着色和结果交接。分项分别计算中位数和第 95 百分位，不能直接相加。
- stereo_support 是融合前通过一致性检查和残差筛选的匹配点占 760 × 760 网格的比例。

### 本机记录

Ryzen 9 9950X，MSVC x64 Release，CPU 推理，启用 AVX2。三张图各预热一次并重复 20 次。单位均为毫秒。

| 场景 | 双目 P50 | 模型 P50 | 融合 P50 | 深度 P50 | 深度 P95 | 含着色 P50 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 衣柜与床 07-24-19 | 480 | 434 | 15 | 495 | 543 | 503 |
| 门与杯子 07-24-36 | 435 | 425 | 14 | 449 | 487 | 457 |
| 瓷砖参考图 | 498 | 470 | 14 | 513 | 579 | 521 |

模型和参数加载约 194–210 ms，读图约 17–18 ms。顺序处理约 2 帧/秒。以上为静态文件复测，实际相机的排队、曝光、传输和显示延迟还需接入相机后测量。

逐像素对照 Python 通用模式的 16 位 Z_mm.png，三张图的绝对差 P95 均为 1 mm，最大差依次为 5、8、4 mm。这是实现之间的差异，没有实测距离真值。复算 Python 参照时需显式输入图片并选择 `--mode adaptive`，包括 scene/reference.jpg。

## 接入 C++ 的工作量

[depth.hpp](../native/depth.hpp) 提供复用接口。创建一次 `click::Engine engine(click::executableDir())`，逐帧传入 BGR8 双目图并调用 `engine.run(pair)`。返回结果含以米为单位的 Z、彩色图、匹配比例和分段耗时。单个实例复用输入缓冲区，按顺序调用。实时接入可用单个工作线程只取最新帧，避免旧帧累积。

[stereo.cpp](../native/stereo.cpp) 负责校正、垂直误差拟合、双向 SGBM 和匹配筛选。[depth.cpp](../native/depth.cpp) 并行运行 518 × 518 的模型推理和双目匹配。[fusion.cpp](../native/fusion.cpp) 用单调曲线将相对深度换算为米，在位置及相对深度相近的点之间平滑残差。没有固定距离补偿。

[fast.cpp](../native/fast.cpp) 复用固定版本的 OpenCV 三向匹配内核，保留原有搜索范围、四条带和重叠宽度。每个方向分两组调度，运行时检查 AVX2。用 `-DFAST_SGBM=OFF` 可只用 OpenCV 公共接口。更换 OpenCV 版本时应复核内核和内部缓冲区接口。当前耗时集中在匹配和模型，单独优化界面或融合对帧率影响较小。
