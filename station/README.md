# ClickCamera 局域网拍照站

在可信局域网内用手机或电脑访问 `http://板端IPv4:8080/`。页面资源随应用部署，不使用 CDN。首次输入设备的 8 位访问码，浏览器会保存连接凭据。右上角可查看设备信息、切换 180° 显示方向或断开本机连接。

- 拍摄时打开相机，跳过曝光预热帧，保留一个 JPEG 后立即释放。页面不持续拉取视频。多端同时拍摄时只接受一份任务，其他请求收到 HTTP 409。
- 原图可切换左右视图。深度、对比与点选测距使用左图。X 向右，Y 向下，Z 向前，读数为到左光心的直线距离。显示旋转不改变下载的图像或原始坐标。时间使用板端本地时间。
- 双目匹配不足会显示相对远近。单目只提供同一张图内的远近百分比。模型不可用时保留原图。深度值为估算，弱纹理、遮挡和反光区域尤其需要谨慎。
- 下载按钮提供相机原始 JPEG 和 16 位 PNG。米制图的像素值为光轴深度 Z（毫米）。相对图的数值越大越远，不可转换成米。图像在板端内存中保留最近 6 张，所有已连接用户共享。清空历史、服务重启或升级都会丢失历史，需要留存时先下载。

## 标定采集

打包时使用 [station/fit.json](fit.json) 中的双目标定参数。当前模组启用纵向校正，保留原基线及内参，详见[实拍复核](../calibration/Q6A.md)。单目模式不使用这些参数。

点击首页的 DEBUG 进入 `/debug`，详见[棋盘格采集与求解](../calibration/README.md)。登录后可控制采集、浏览、下载及永久删除原图。标定数据单独保存在 `~/.local/share/clickcamera/calibration/`，不会被首页清空、重启或常规升级删除。请在停止采集、完成导出后再升级。此页面和主站共用访问码，只应在受信任的局域网开放。

## 运维

当前服务使用系统级 systemd 单元，以普通用户 radxa 运行。板端执行以下命令。

```bash
cd ~/.local/share/clickcamera
cut -d' ' -f1 access
systemctl is-enabled clickcamera
systemctl status clickcamera --no-pager
curl --noproxy '*' http://127.0.0.1:8080/health
sudo journalctl -u clickcamera -n 50 --no-pager
ls -l /dev/v4l/by-id/
```

`access` 的第二列是身份凭据，勿公开、上传或截图。首次部署时生成，升级保留。断开本机连接只清除当前浏览器的 Cookie。如果需要撤销所有人的访问，在板端运行以下命令重置访问码和连接凭据。

```bash
cd ~/.local/share/clickcamera
umask 077
python3 -c 'import secrets; print(secrets.randbelow(90000000)+10000000, secrets.token_urlsafe(32))' > access.new
mv -f access.new access
sudo systemctl restart clickcamera
cut -d' ' -f1 access
```

服务在 IPv4 监听，应用只处理回环地址和配置的私有子网。使用 HTTP 明文传输，访问码不提供传输加密。只在可信局域网使用，勿把端口映射到公网。建议为板端设置 DHCP 地址保留。更换网段时先修改 `server.network`。

## 换相机或修改配置

板端实际配置是 `~/.local/share/clickcamera/config.toml`。仓库的 [config.toml](config.toml) 仅在首次部署时复制。编辑后执行 `sudo systemctl restart clickcamera`。更换设备后先用 `ls -l /dev/v4l/by-id/` 确认图像节点，使用相机支持的 MJPEG 尺寸。驱动可能将请求帧率调整到相近档位。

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

上例仅替换 camera 段。支持 Linux V4L2 单平面 UVC MJPEG。原双目模式使用 3040 × 1520 及 [fit.json](../scene/fit.json)，换双目模组需要重新核对几何参数。浏览器手动设置的方向优先。depth.engine 可为 auto、cpu、off。auto 优先使用 QNN HTP，初始化出错时改用浮点 CPU 模型。仅拍照选 off。服务不主动重启 CDSP。

## 从 Windows 升级或回退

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

全新 Q6A 需要先按[板端运行环境](../native/q6a/README.md)准备 g++、pkg-config、OpenCV、Vulkan、glslc、Python 3.12、curl、flock 和可用的 FastRPC。首次部署会从 `~/clickcamera-q6a` 复制 py、depth_anything_v2-onnx-w8a16 和 depth-anything-v2-small.onnx，也可用 RUNTIME 环境变量指定已有运行时目录。网络受限时，可从同平台已部署设备复制完整 assets 目录，避免下载。更换 SoC、模型或 QNN 版本后应重新生成对应的 HTP 缓存。后续更新只传代码、前端和相机参数，无需联网安装依赖。

## 验证与性能

开发机安装根目录 requirements.txt 后执行 `python station/test_station.py -v`。离线测试覆盖配置、访问控制、并发冲突、历史淘汰、清空和毫米图读回。/health 只检查服务初始化，部署后请实际拍摄一张确认 USB 和模型。

在 Q6A 上，C++ 使用 V4L2 mmap 获取 JPEG，OpenCV 解码只做一次。模型会话常驻，Vulkan 稀疏匹配和 NPU 推理并行。预热设置为 5 帧时，实测一次双目拍照板端约 1.2 秒，主要时间用于开启相机和曝光稳定，深度计算约 0.13 秒。时间不含网络传输与浏览器绘制。显示端复用压缩的 16 位深度数据，移动测量点不发网络请求。仅下载时编码完整 PNG。
