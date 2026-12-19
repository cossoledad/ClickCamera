$ErrorActionPreference = 'Stop'
$deps = Join-Path $PSScriptRoot '.deps'
New-Item -ItemType Directory -Force -Path $deps | Out-Null

function Get-VerifiedPackage($url, $dest, $hash) {
    if ((Test-Path -LiteralPath $dest) -and (Get-FileHash -LiteralPath $dest).Hash -eq $hash) { return }
    & curl.exe --fail --location --retry 2 --show-error --output "$dest.part" $url
    if ($LASTEXITCODE -ne 0 -or (Get-FileHash -LiteralPath "$dest.part").Hash -ne $hash) { throw "Download or checksum failed: $url" }
    Move-Item -LiteralPath "$dest.part" -Destination $dest -Force
}

if (!(Test-Path "$deps/opencv/build/x64/vc16/lib/opencv_world510.lib")) {
    Get-VerifiedPackage 'https://github.com/opencv/opencv/releases/download/5.1.0/opencv-5.1.0-windows.exe' "$deps/opencv.exe" '7f3365154dcc3543eb75855e9dd1e144e94c7f666be16ed2e563faa5d93b0b7b'
    & tar.exe -xf "$deps/opencv.exe" -C $deps opencv/build/include opencv/build/x64/vc16/bin/opencv_world510.dll opencv/build/x64/vc16/lib/opencv_world510.lib opencv/LICENSE.txt opencv/build/etc/licenses
    if ($LASTEXITCODE -ne 0) { throw 'OpenCV extraction failed' }
}
if (!(Test-Path "$deps/onnxruntime-win-x64-1.24.4/lib/onnxruntime.lib")) {
    Get-VerifiedPackage 'https://github.com/microsoft/onnxruntime/releases/download/v1.24.4/onnxruntime-win-x64-1.24.4.zip' "$deps/ort.zip" 'd2319fddfb6ea4db99ccc4b60c85c517bcd855721f5daa6a06d40d7cb2ee2357'
    & tar.exe -xf "$deps/ort.zip" -C $deps
    if ($LASTEXITCODE -ne 0) { throw 'ONNX Runtime extraction failed' }
}
$modelDir = Join-Path $PSScriptRoot '../models'
New-Item -ItemType Directory -Force -Path $modelDir | Out-Null
Get-VerifiedPackage 'https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/main/onnx/model.onnx' "$modelDir/depth-anything-v2-small.onnx" 'afb6a5c28f3b6bf1618c6e43f02073ef9dfdc70e937502d51603e57b0a1df10c'

# Extract only the 3-way kernel from the pinned OpenCV release. Keep upstream notices.
$src = 'https://raw.githubusercontent.com/opencv/opencv/5.1.0/modules'
Get-VerifiedPackage "$src/stereo/src/stereosgbm.cpp" "$deps/sgbm.cpp" '3A7C11F3AB950D750CDA07C1555FD84BFC2C48461A6860DF8BB038091812242C'
Get-VerifiedPackage "$src/core/include/opencv2/core/utils/buffer_area.private.hpp" "$deps/buffer.private.hpp" '3F51E899790C855C331013F5C056A5FC1647B62E48952E311F800DD97D230CE5'
$source = Get-Content -Raw "$deps/sgbm.cpp"
$kernel = $source.Substring(0,$source.IndexOf('#include')) + "// Modified for ClickCamera: 3-way only, separate stripe scheduler.`n"
$start = $source.IndexOf('typedef uchar PixType')
$kernel += $source.Substring($start,$source.IndexOf('class BufferSGBM')-$start)
$start = $source.IndexOf('class BufferSGBM3Way')
$kernel += $source.Substring($start,$source.IndexOf('class StereoSGBMImpl')-$start)
$kernel.Replace('parallel_for_(', 'runStripes(') | Set-Content -Encoding utf8 "$deps/sgbm.inc"
(Get-Content -Raw "$deps/buffer.private.hpp").Replace('#include <opencv2/core/private.hpp>', '// ClickCamera uses the installed SDK headers') | Set-Content -Encoding utf8 "$deps/buffer.hpp"
