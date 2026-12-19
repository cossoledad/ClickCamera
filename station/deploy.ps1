param(
    [string]$Target = $env:CLICKCAMERA_TARGET,
    [switch]$Rollback,
    [string]$Bundle
)
$ErrorActionPreference = 'Stop'
if (!$Bundle -and $Target -notmatch '^radxa@[a-zA-Z0-9.-]+$') {
    throw "Use -Target radxa@HOST or set CLICKCAMERA_TARGET."
}
$root = Split-Path $PSScriptRoot -Parent
$tag = "clickcamera-" + [guid]::NewGuid().ToString("N")
$package = Join-Path ([IO.Path]::GetTempPath()) "$tag.tar.gz"
$task = if ($Rollback) { "rollback" } else { "install" }
try {
    & tar.exe -czf $package -C $root station/auth.py station/pam_check.py station/clickcamera.pam station/clickcamera-pam.socket station/clickcamera-pam@.service station/live.py station/rtc-requirements.txt station/web/camera.svg station/web/monitor.js station/recording.py station/web/debug.html station/web/debug.css station/web/debug.js output/pdf/ClickCamera-A4.pdf station/web/index.html station/web/app.css station/web/app.js station/web/iris.svg station/start.sh station/build.sh station/deploy.sh station/engine.py station/server.py station/camera.cpp station/config.toml station/clickcamera.service native/depth.hpp native/fusion.cpp native/stereo.cpp native/q6a/uvc.hpp native/q6a/compute.hpp native/q6a/sparse.comp native/q6a/sparse.cpp native/q6a/probe.cpp native/q6a/qnn.py station/fit.json
    if ($LASTEXITCODE) { throw 'Cannot create package' }
    if ($Bundle) { Copy-Item -LiteralPath $package -Destination $Bundle; return }
    & scp.exe $package "${Target}:$tag.tar.gz"
    if ($LASTEXITCODE) { throw 'SCP failed' }
    & ssh.exe -t $Target "set -e; umask 077; mkdir $tag; tar xzf $tag.tar.gz -C $tag; bash $tag/station/deploy.sh $task; rm -r -- $tag $tag.tar.gz"
    if ($LASTEXITCODE) { throw 'Deployment failed' }
} finally {
    if (Test-Path -LiteralPath $package) { Remove-Item -LiteralPath $package }
}
