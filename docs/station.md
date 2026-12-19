# ClickCamera 局域网拍照与实时监控

## 系统登录

在可信局域网内用手机或电脑打开 `https://板端IPv4:30129/`。旧 HTTP 首页会跳转到 HTTPS。首次部署会在板端生成有效期一年的自签名证书。若浏览器提示证书不受信任，请通过已确认的 SSH 连接执行以下命令，将结果与浏览器显示的 SHA-256 证书指纹核对。无法确认身份时不要输入密码。

```bash
openssl x509 -in ~/.local/share/clickcamera/camera.crt -noout -fingerprint -sha256 -dates
```

在浏览器原生登录框中输入 `radxa` 及其 Linux 系统密码。浏览器可能复用已登录的凭据，在共享设备上建议使用隐私窗口，用完后关闭全部隐私窗口。原访问码和 Cookie 不再授予访问权限。

服务在 TLS 内使用 HTTP Basic，页面、静态资源、DEBUG、视频和 API 都需要鉴权。仅板端回环地址的健康检查例外。独立的 systemd 套接字服务以 radxa 身份调用 PAM，检查密码和账户状态。每次请求仍需携带凭据，服务仅在内存缓存成功凭据的带密钥摘要 60 秒，修改密码后可重启服务立即失效。全站每分钟累计 6 次 PAM 失败后临时限流。

## 拍照

- 拍摄时打开相机，跳过曝光预热帧，保留一个 JPEG 后立即释放。页面不持续拉取视频。多端同时拍摄时只接受一份任务，其他请求收到 HTTP 409。
- 原图可切换左右视图。深度、对比与点选测距使用左图。X 向右，Y 向下，Z 向前，读数为到左光心的直线距离。显示旋转不改变下载的图像或原始坐标。时间使用板端本地时间。
- 双目匹配不足会显示相对远近。单目只提供同一张图内的远近百分比。模型不可用时保留原图。深度值为估算，弱纹理、遮挡和反光区域尤其需要谨慎。
- 下载按钮提供相机原始 JPEG 和 16 位 PNG。米制图的像素值为光轴深度 Z（毫米）。相对图的数值越大越远，不可转换成米。板端内存默认保留最近 20 张，`server.history` 可设为 1 到 20，所有已连接用户共享。清空历史、服务重启或升级都会丢失历史，需要留存时先下载。

## 选择分辨率

拍照和监控均可直接切换[模组的 12 档分辨率](resolutions.md)，默认双目 3840 × 1080。相机名称下方选择拍照尺寸，实时画面下方选择共享视频源尺寸。每张历史照片保留拍摄时的参数。标定页始终采集 3040 × 1520 双目原片。

## 实时监控

- 仅打开「实时监控」的可见页面会请求视频。切回拍照、结束监控、切到后台或关闭页面会断开。无帧请求约 0.8 秒后采集线程释放设备。异常断网时，已连接会话的心跳超时为 10 秒。回到页面自动重连。
- 自动和流畅模式下，双目显示左眼，单目显示完整画面。选择「原始分辨率」可直接查看相机输出的完整 JPEG 帧，包括双目左右两眼。监控不推理深度、不录音、不保存视频，也不占用照片历史。多个观看端共用一条 UVC 采集线程，每端仅取最新帧。拍照和标定优先，期间监控可能暂停或重连。
- 页面、API 和信令共用 TCP 30129。WebRTC 使用局域网直连和系统随机分配的 UDP 高端口，板端范围可查 `cat /proc/sys/net/ipv4/ip_local_port_range`。无需外部 STUN 或 TURN，最多同时建立 4 个 WebRTC 会话。
- 当前相机默认请求 30 FPS，WebRTC 预览最长边 640 像素。可用 `camera.live_fps` 调整采集帧率。浏览器根据丢包、抖动和解码帧率临时降档，至少 14 秒后再尝试恢复。可手动选择「流畅优先」。WebRTC 不可用或卡住时，自动改用同端口的 JPEG 兼容预览，每次仅请求一帧，上限 8 FPS。

## 标定采集

打包时使用 [station/fit.json](../station/fit.json) 中的双目标定参数。当前模组启用纵向校正，保留原基线及内参，详见[实拍复核](calibration-results.md)。单目模式不使用这些参数。

从设置中的 DEBUG 进入 `/debug`，详见[棋盘格采集与求解](calibration.md)。登录后可控制采集、浏览、下载及永久删除原图。标定数据单独保存在 `~/.local/share/clickcamera/calibration/`，不会被首页清空、重启或常规升级删除。请在停止采集、完成导出后再升级。

## 运维

部署自动启用 systemd 服务，以普通用户 radxa 运行。开机时异步等待相机节点约 8 秒，缺失时正常退出。运行中节点连续消失超过 3 秒也会退出。正常退出不会循环重启，重新接入后执行 `sudo systemctl start clickcamera`。板端可用以下命令查看状态。

```bash
cd ~/.local/share/clickcamera
systemctl is-enabled clickcamera
systemctl status clickcamera clickcamera-pam.socket --no-pager
curl --noproxy '*' --cacert camera.crt https://127.0.0.1:30129/health
sudo journalctl -u clickcamera -n 50 --no-pager
ls -l /dev/v4l/by-id/
```

服务在 IPv4 监听，只处理回环地址和配置的私有子网。勿将端口映射到公网。建议为板端设置 DHCP 地址保留。更换网段时同时更新 `server.network` 和证书中的地址。证书到期或地址变化时，备份并移出 `camera.crt` 和 `camera.key` 后重新部署，再核对新指纹。也可自行配置受信任的证书与私钥，证书须含部署检查使用的 IP 127.0.0.1。私钥只留在板端，权限 0600。

## 换相机或修改配置

板端实际配置是 `~/.local/share/clickcamera/config.toml`。仓库的 [config.toml](../station/config.toml) 仅在首次部署时复制。编辑后执行 `sudo systemctl restart clickcamera`。更换设备后先用 `ls -l /dev/v4l/by-id/` 确认图像节点，使用相机支持的 MJPEG 尺寸。驱动可能将请求帧率调整到相近档位。

```toml
[camera]
name = "地下室"
device = "/dev/video2"
mode = "mono"
width = 1280
height = 720
fps = 30
warmup = 5
rotate180 = false
```

上例仅替换 camera 段，适用于独立单目相机，仅展示配置的尺寸。当前双目模组保持 `mode = "stereo"` 即可切换全部 12 档，width 和 height 可设为表中任一双目尺寸作为默认值。支持 Linux V4L2 单平面 UVC MJPEG。换双目模组需重新核对[标定参数](../station/fit.json)及裁切。浏览器手动设置的方向优先。depth.engine 可为 auto、cpu、off。auto 优先使用 QNN HTP，初始化出错时改用浮点 CPU 模型。仅拍照选 off。服务不主动重启 CDSP。

## 从 Windows 升级或回退

首次部署系统登录需要 OpenSSL 和 Ubuntu 的 `python3-pam`。部署脚本会尝试通过 apt 安装缺失的 PAM 绑定，离线设备可提前安装匹配系统架构和版本的软件包。回退到引入系统登录前的版本将恢复旧版 HTTP 和访问码机制。

首次启用 WebRTC 时，在可联网的电脑上准备适配 Q6A 的 Python 3.12 ARM64 离线依赖。已安装的设备升级时可跳过。安装脚本会核对哈希并将依赖放到独立的 `assets/rtc-1.17.2`，不修改系统 Python。未提供依赖时仍可用 JPEG 预览。

```powershell
python -m pip download --platform manylinux_2_28_aarch64 --platform manylinux_2_17_aarch64 --platform manylinux2014_aarch64 --python-version 312 --only-binary=:all: --no-deps --require-hashes -r station/rtc-requirements.txt --dest native/build/rtcdeps
ssh radxa@板端IPv4 "mkdir -p ~/clickcamera-wheels"
scp native/build/rtcdeps/*.whl radxa@板端IPv4:~/clickcamera-wheels/
```

从旧拍照站首次升级时，部署脚本将原默认端口 8080 迁移到 30129，原默认历史容量 6 调为 20。首次升级到支持多分辨率的版本时，原固定双目 3040 × 1520 改为推荐档 3840 × 1080。自定义设备、方向和网段保持原值。回退会同时恢复上个版本的配置快照 `previous.toml`，访问码保持不变。

在项目根目录用 PowerShell 运行。需要 Windows OpenSSH、tar 和板端 sudo 权限。SSH 和 sudo 按需交互验证。可用环境变量 CLICKCAMERA_TARGET 代替 -Target。

```powershell
.\station\deploy.ps1 -Target radxa@板端IPv4
.\station\deploy.ps1 -Target radxa@板端IPv4 -Rollback
```

第一行执行安装或升级，第二行仅在需要回退时执行。也可通过离线包完成同一过程。

```powershell
.\station\deploy.ps1 -Bundle "$env:TEMP\clickcamera.tgz"
scp "$env:TEMP\clickcamera.tgz" radxa@板端IPv4:~/
```

在板端执行以下命令。

```bash
src=$(mktemp -d)
tar xzf ~/clickcamera.tgz -C "$src"
bash "$src/station/deploy.sh"
```

部署目录为 `~/.local/share/clickcamera`。每次先在 releases 下构建并检查候选版本，再切换 current 符号链接并重启。健康检查失败时尝试恢复原版本。previous 保存上一个应用版本，回退会交换两个版本。配置、凭据、模型和 systemd 单元独立于应用版本。原生输入文件未变化时复用编译结果。更新编译器、OpenCV 或系统库后可执行 `REBUILD=1 bash station/deploy.sh` 强制编译。旧版本不会自动删除。

全新 Q6A 需要先按[板端运行环境](q6a.md)准备 g++、pkg-config、OpenCV、Vulkan、glslc、Python 3.12、curl、flock 和可用的 FastRPC。首次部署会从 `~/clickcamera-q6a` 复制 py、depth_anything_v2-onnx-w8a16 和 depth-anything-v2-small.onnx，也可用 RUNTIME 环境变量指定已有运行时目录。网络受限时，可从同平台已部署设备复制完整 assets 目录，避免下载。更换 SoC、模型或 QNN 版本后应重新生成对应的 HTP 缓存。后续更新只传代码、前端和相机参数，无需联网安装依赖。

## 验证与性能

开发机安装根目录 requirements.txt 后执行 `python station/test_station.py -v`。离线测试覆盖配置、访问控制、预览共享和空闲释放、并发冲突、历史淘汰、清空和毫米图读回。/health 只检查服务初始化，部署后请实际拍摄一张确认 USB 和模型。

以下为 3040 × 1520 档在 Q6A 双目模组与同网段 Chrome 的一次实测。帧率来自浏览器解码统计，不能推算端到端延迟。

| 操作 | 观察结果 |
| --- | --- |
| 开启监控，切换流畅优先，再切回自动 | 640 × 640 约 30 FPS → 320 × 320 约 10 FPS → 640 × 640 约 30 FPS |
| 另一页面在监控期间拍照 | 短暂停流，拍摄共 1115 ms，含深度计算 158 ms，随后自动恢复 |
| 在测试浏览器的统计回调中注入一次 100 ms 抖动 | 降至 320 × 320，随后恢复 640 × 640。这只验证切换逻辑，未测试真实弱网 |
| 模拟 WebRTC 统计接口失败 | 自动改用 320 × 320 JPEG，约 8 FPS |
| 退出监控 | 状态接口的 `live` 变为 false，`fuser /dev/video2` 无相机占用 |

在 Q6A 上，C++ 使用 V4L2 mmap 获取 JPEG，OpenCV 解码只做一次。模型会话常驻，Vulkan 稀疏匹配和 NPU 推理并行。预热设置为 5 帧时，实测一次双目拍照板端约 1.2 秒，主要时间用于开启相机和曝光稳定，深度计算约 0.13 秒。时间不含网络传输与浏览器绘制。显示端复用压缩的 16 位深度数据，移动测量点不发网络请求。仅下载时编码完整 PNG。
