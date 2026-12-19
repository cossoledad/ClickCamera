# Q6A 双目图像获取测试

相机以一个 UVC 视频流传送左右并排的 MJPEG，单帧 3040 × 1520，左右各 1520 × 1520。本次设备 USB ID 为 `1bcf:0b15`，使用 uvcvideo 驱动，USB 协商速率 480 Mbit/s。图像节点是 `/dev/video2`，`/dev/video3` 为元数据节点。前两个 video 节点为板载编解码器。重新插拔后编号可能变化，优先使用 by-id 下的 video-index0。

## 复测

在板端含 [capture.cpp](../native/q6a/capture.cpp) 和 [uvc.hpp](../native/q6a/uvc.hpp) 的目录下执行。只依赖 Linux V4L2 头文件、g++、pkg-config 和 OpenCV 4。现有 Q6A 已在 `~/clickcamera-q6a/capture-test` 放置源码和可执行程序。测试期间避免同时从网页拍摄，两者共用相机。

```bash
ls -l /dev/v4l/by-id/
g++ -O3 -std=c++17 capture.cpp -o capture $(pkg-config --cflags --libs opencv4)
cam=/dev/v4l/by-id/usb-STYT_220117_K_USB_Camera_01.00.00-video-index0
out=$(mktemp -d /dev/shm/clickcamera.XXXXXXXX)
echo "$out"
taskset -c 4-7 ./capture "$cam" 30 300 raw "$out/raw"
taskset -c 4-7 ./capture "$cam" 30 300 decode "$out/decode"
```

参数依次为设备、请求帧率、计时帧数、模式和输出前缀。预热帧数等于请求帧率值。工具在停止采集后保存最后一帧的原始 JPEG 和逐帧 CSV，同名前缀会覆盖原文件。临时目录位于内存盘，重启后不保留。不要将未确认可公开的画面提交到仓库。

使用现有板端环境验证单张图的深度计算，可在同一终端执行以下命令。

```bash
cd ~/clickcamera-q6a/sparse-test
taskset -c 4-7 ./run.sh depth --sparse --runs 2 --output "$out" "$out/decode.jpg"
```

## 实测

| 模式 | 请求 FPS | 计时帧数 | 实测 FPS | 到帧间隔 P95 | 解码 P50 / P95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 只采集 | 30 | 300 | 16.15 | 64.03 ms | — |
| 逐帧解码 | 30 | 300 | 16.15 | 64.33 ms | 35.59 / 37.46 ms |
| 只采集 | 15 | 90 | 15.03 | 68.13 ms | — |
| 只采集 | 25 | 90 | 16.12 | 64.10 ms | — |
| 逐帧解码复测 | 30 | 120 | 16.14 | 64.36 ms | 35.40 / 37.42 ms |

五次独立开流各自的 V4L2 序号均连续。raw 模式检查错误标记、长度和 JPEG 起始标记，decode 模式额外验证 OpenCV 解码及尺寸，420 帧全部解码成功。FPS 按首末出队时刻之差和间隔数计算。CSV 的 arrival_ms 和 v4l2_ms 各自从第一帧起算，不能相减推导曝光到主机的延迟。序号连续也不能证明传感器实际曝光了 30 次每秒。

本次白墙和书本场景下，关闭解码后到帧速率没有明显提升，30 FPS 的限制原因尚未确认。已有深度流程成功处理一张新采样帧，保留 514 个双目支持点，预热后两次计算中位数为 117.21 ms。此项只验证输入兼容性，未测实时视频吞吐量或真实距离误差。
