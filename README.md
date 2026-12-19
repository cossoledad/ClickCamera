# ClickCamera

用手机或电脑在局域网内访问 Radxa Q6A，按需查看实时画面、拍照和点选测距。双目照片提供米制深度估算，单目照片显示相对远近。实时预览不运行深度推理。

- **访问**　打开 `https://板端IPv4:30129/`，首次[核对证书](docs/station.md#系统登录)，在浏览器登录框中输入 `radxa` 和设备系统密码。
- **选画幅**　拍照和监控各支持 6 档双目、6 档单目，默认双目 **3840 × 1080**。
- **部署**　按[拍照站指南](docs/station.md)准备板端环境，再运行 `.\station\deploy.ps1 -Target radxa@板端IPv4`。

[文档目录](docs/README.md) · [分辨率与标定](docs/resolutions.md) · [实测结果](docs/results.md) · [Windows 本机版](docs/win32.md)
