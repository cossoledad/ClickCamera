# ClickCamera 文档

## 使用与部署

| 文档 | 内容 |
| --- | --- |
| [局域网拍照站](station.md) | HTTPS、系统登录、拍照、监控、离线部署、升级和回退 |
| [分辨率与深度](resolutions.md) | 12 档选择、原始视频、视场变化与参数换算 |
| [双目标定](calibration.md) | A4 打印、定时采集、筛图和求解 |
| [标定实测](calibration-results.md) | 两批采集、参数取舍和实拍复核 |

## 开发与复测

| 文档 | 内容 |
| --- | --- |
| [Q6A 运行环境](q6a.md) | 构建、迁移、模型和 NPU 验证 |
| [相机采集测试](capture.md) | V4L2 节点、帧率与 JPEG 解码 |
| [稀疏双目与深度融合](sparse.md) | GPU 与 NPU 并行、误差和性能 |
| [样例与结果](results.md) | 原片、深度图、交互对比、测试日志 |
| [Windows 原生程序](win32.md) | MSVC、CMake、VS Code 和性能测试 |
| [Python 网页演示](python-demo.md) | 本机安装、上传、XYZ 导出和复算 |
| [早期固定场景](fixed-scene.md) | 砖墙尺度、坐标系和离线查看器 |

命令默认在仓库根目录执行，板端命令及特殊工作目录见各篇说明。早期实验与桌面程序使用 3040 × 1520 原片，12 档切换适用于 Q6A 拍照站。
