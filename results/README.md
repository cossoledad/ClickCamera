# 深度测试数据与结果

三个样本均为 3040 × 1520 的原始左右双目图，每个镜头 1520 × 1520。点击下表的文件可查看单张图。下载仓库后，双击 [Q6A.html](q6a/Q6A.html) 可离线切换场景、拖动分界线、比较深度差值和耗时。

| 输入 | Q6A 稀疏匹配 | Q6A SGBM 380 | Q6A SGBM 760 | Win32 CPU |
| --- | --- | --- | --- | --- |
| [瓷砖墙](../scene/reference.jpg) | [彩色](q6a/sparse-reference-color.png) · [毫米](q6a/sparse-reference-mm.png) | [彩色](q6a/380-reference-color.png) | [彩色](q6a/760-reference-color.png) | [彩色](win32/reference-color.png) · [日志](win32/reference.log) |
| [衣柜与床](../scene/bed.jpg) | [彩色](q6a/sparse-bed-color.png) · [毫米](q6a/sparse-bed-mm.png) | [彩色](q6a/380-bed-color.png) | [彩色](q6a/760-bed-color.png) | [彩色](win32/bed-color.png) · [日志](win32/bed.log) |
| [门与杯子](../scene/door.jpg) | [彩色](q6a/sparse-door-color.png) · [毫米](q6a/sparse-door-mm.png) | [彩色](q6a/380-door-color.png) | [彩色](q6a/760-door-color.png) | [彩色](win32/door-color.png) · [日志](win32/door.log) |

每个 `-color.png` 都有对应的 `-mm.png`，后者为 16 位单通道的左相机光轴深度 Z，单位毫米。不同场景各自着色，跨场景请比较数值。到左相机光心的直线距离 D 与空间坐标示例见[固定机位结果](../depth_result/README.md)。

## 复核数据

安装根目录 `requirements.txt` 后，在仓库根目录运行 `python results/verify.py`。无需模型或开发板，即可检查三组输入、12 对输出、计时分位数、QNN 执行记录及相对深度差。统计来自浮点 Z，归档时将 Z 四舍五入到毫米。比较两张毫米图时允许 1 mm 的量化差。

```python
import cv2
z_mm = cv2.imread("results/q6a/sparse-bed-mm.png", cv2.IMREAD_UNCHANGED)
print(float(z_mm[760, 760]) / 1000, "m")
```

## 测试口径与证据

- [Q6A 三方案](../native/q6a/SPARSE.md) 使用同一 HTP 模型。每图预热一帧，分别计时 [760 档 3 帧](q6a/760.log)、[380 档 10 帧](q6a/380.log)、[GPU 稀疏 30 帧](q6a/sparse.log)。双目和模型并行运行。另存[单独匹配耗时](q6a/stereo.log)、[合成几何检查](q6a/check.log)及[早期基线](q6a/baseline)。
- [metrics.json](q6a/metrics.json) 按场景和方案组织。`total_ms` 与 `p95_ms` 是总计算时间的中位数和第 95 百分位。`mae_cm`、`p95_cm` 对照同场景的 HTP + SGBM 760，`cpu_*` 对照浮点 CPU 模型 + SGBM 760。三张图用于开发和复测，未提供真实距离标签。
- [Win32](../native/README.md) 使用浮点模型，在 Ryzen 9 9950X 上预热后计时 20 帧。`depth_ms` 为已解码图像到 Z 的时间，`total_ms` 还含着色。[程序截图](win32/preview.png)
- 反复冷启动时曾出现 [HTP 初始化失败](q6a/htpcheck.log)。单独重启 CDSP 后[独立复测](q6a/htp-recheck.log)和连续推理均成功。日志内的工作目录及 SDK 路径已替换为占位符。

后续修改算法时，建议在独立目录复测三组照片并保留相同的计时边界，重点检查第三组的桌面与右侧前景。实时相机接入后还需单独测量采集到显示的延迟。
