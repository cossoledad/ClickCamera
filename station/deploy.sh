#!/usr/bin/env bash
# Run as radxa, not root. Keep config, TLS identity and runtime outside releases.
set -euo pipefail
umask 077
base="$HOME/.local/share/clickcamera"
src=$(cd "$(dirname "$0")/.." && pwd)
cd "$src"
[[ $(id -un) == radxa && $HOME == /home/radxa ]] || { echo "Deploy as radxa"; exit 1; }
mkdir -p "$base/releases"
exec 9>"$base/deploy.lock"
flock -n 9 || { echo "Another deployment is running"; exit 1; }
config="$base/config.toml"
key="$base/access"  # only used when rolling back to a legacy build
link() {
    ln -sfn "$1" "$base/.$2-next"
    mv -Tf "$base/.$2-next" "$base/$2"
}
previous=$(readlink "$base/current" || true)
case "${1:-install}" in
install)
    if [[ ! -d "$base/assets" ]]; then
        runtime=${RUNTIME:-"$HOME/clickcamera-q6a"}
        tmp=$(mktemp -d "$base/runtime.XXXXXXXX")
        cp -a "$runtime"/{py,depth_anything_v2-onnx-w8a16,depth-anything-v2-small.onnx} "$tmp/"
        mv -T "$tmp" "$base/assets"
    fi
    if [[ ! -f "$config" ]]; then cp station/config.toml "$config"; fi
    release=$(mktemp -d "$base/releases/$(date +%Y%m%d-%H%M%S)-XXXX")
    cp -R station/{start.sh,build.sh,camera.cpp,engine.py,server.py,auth.py,recording.py,live.py,web} \
        native/{depth.hpp,stereo.cpp,fusion.cpp} station/fit.json \
        native/q6a/{compute.hpp,uvc.hpp,sparse.cpp,sparse.comp,probe.cpp,qnn.py} "$release/"
    cp output/pdf/ClickCamera-A4.pdf "$release/web/board.pdf"
    ln -s "$base/assets"/{py,depth_anything_v2-onnx-w8a16,depth-anything-v2-small.onnx} "$release/"
    rtc="$base/assets/rtc-1.17.2"
    if [[ ! -d "$rtc" && -d "$HOME/clickcamera-wheels" ]]; then
        tmp=$(mktemp -d "$base/assets/.rtc.XXXXXXXX")
        python3 -m pip install --no-index --find-links "$HOME/clickcamera-wheels" \
            --only-binary=:all: --no-compile --no-deps --require-hashes \
            -r station/rtc-requirements.txt --target "$tmp"
        mv -T "$tmp" "$rtc"
    fi
    if [[ -d "$rtc" ]]; then
        ln -s "$rtc" "$release/rtc"
        PYTHONPATH="$rtc" python3 -B -c 'import aiortc, av'
    else
        echo "WebRTC wheels unavailable, using JPEG preview" >&2
    fi
    chmod +x "$release"/*.sh
    # Web and Python changes can reuse the last native build.
    fingerprint=$(cd "$release" && sha256sum ./*.cpp ./*.hpp ./*.comp build.sh)
    if [[ -n "$previous" && -f "$previous/build.inputs" && "$fingerprint" == "$(cat "$previous/build.inputs")" && -z "${REBUILD:-}" ]]; then
        cp "$previous"/{camera.so,DESCRIBE.spv,SEARCH.spv,REFINE.spv} "$release/"
    else
        "$release/build.sh"
    fi
    printf '%s\n' "$fingerprint" > "$release/build.inputs"
    ;;
rollback)
    release=$(readlink "$base/previous")
    [[ -n "$previous" && -x "$release/start.sh" ]] || exit 1 ;;
*) echo "Usage: bash station/deploy.sh [install|rollback]"; exit 2 ;;
esac
next=$(mktemp "$base/config.XXXXXXXX")
saved=$(mktemp "$base/config.XXXXXXXX")
trap 'rm -f -- "$next" "$saved"' EXIT
cp "$config" "$saved"
cp "$config" "$next"
# Migrate only legacy defaults. The legacy release rejects history > 12.
if [[ -n "$previous" && -f "$release/live.py" && ! -f "$previous/live.py" ]]; then
    sed -i -E '/^\[server\]/,/^\[/ {
        s/^(port[[:space:]]*=[[:space:]]*)8080([[:space:]#]|$)/\130129\2/
        s/^(history[[:space:]]*=[[:space:]]*)6([[:space:]#]|$)/\120\2/
    }' "$next"
fi
# Only migrate the former fixed stereo preset once. Preserve custom mono inputs.
if [[ ${1:-install} == install && -n "$previous" ]] && ! grep -q '^FORMATS =' "$previous/engine.py"; then
    python3 - "$next" <<'PY'
import pathlib, re, sys, tomllib
path = pathlib.Path(sys.argv[1])
text = path.read_text()
cam = tomllib.loads(text)["camera"]
if (cam["mode"], cam["width"], cam["height"]) == ("stereo", 3040, 1520):
    for name, value in (("width", 3840), ("height", 1080)):
        text = re.sub(rf"(?m)^([ \t]*{name}[ \t]*=[ \t]*)\d+", rf"\g<1>{value}", text, count=1)
    path.write_text(text)
PY
fi
if [[ ${1:-install} == rollback && -f "$base/previous.toml" ]]; then
    cp "$base/previous.toml" "$next"
fi
if [[ -f "$release/auth.py" ]]; then
    if [[ ! -f "$base/camera.crt" && ! -f "$base/camera.key" ]]; then
        san="IP:127.0.0.1,DNS:localhost,DNS:$(hostname),DNS:$(hostname).local"
        for addr in $(hostname -I); do
            if [[ "$addr" =~ ^[0-9.]+$ ]]; then san+=",IP:$addr"; fi
        done
        openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
            -days 365 -subj "/CN=ClickCamera" -addext "subjectAltName=$san" \
            -addext "basicConstraints=critical,CA:FALSE" -addext "extendedKeyUsage=serverAuth" \
            -keyout "$base/camera.key" -out "$base/camera.crt"
    fi
    openssl x509 -in "$base/camera.crt" -noout -fingerprint -sha256
    if ! /usr/bin/python3 -I -c 'import PAM' 2>/dev/null; then
        sudo apt-get -y --no-install-recommends install python3-pam
    fi
    /usr/bin/python3 -I -c 'import PAM'
fi
"$release/start.sh" --config "$next" --key "$key" --check
sudo install -D -m 644 station/pam_check.py /usr/local/lib/clickcamera/pam_check.py
sudo install -m 644 station/clickcamera.pam /etc/pam.d/clickcamera
sudo install -m 644 station/clickcamera-pam.socket station/clickcamera-pam@.service /etc/systemd/system/
if ! cmp -s station/clickcamera.service /etc/systemd/system/clickcamera.service; then
    sudo install -m 644 station/clickcamera.service /etc/systemd/system/clickcamera.service
fi
sudo systemctl daemon-reload
sudo systemctl enable clickcamera.service
mv -f "$next" "$config"
link "$release" current
healthy() {
    port=$(python3 -c 'import tomllib,sys;print(tomllib.load(open(sys.argv[1],"rb"))["server"]["port"])' "$config")
    local scheme=http
    local -a options=()
    if [[ -f "$base/current/auth.py" ]]; then
        scheme=https
        options=(--cacert "$base/camera.crt")
    fi
    sudo systemctl restart clickcamera.service || return 1
    for ((i=0; i<45; i++)); do
        if curl --noproxy '*' --max-time 1 -fs "${options[@]}" "$scheme://127.0.0.1:$port/health" | grep -q '"ready": true'; then
            return 0
        fi
        sleep 1
    done
    return 1
}
if ! healthy; then
    echo "Health check failed" >&2
    mv -f "$saved" "$config"
    if [[ -n "$previous" ]]; then
        link "$previous" current
        healthy && echo "Restored $previous" >&2
    fi
    exit 1
fi
if [[ -n "$previous" ]]; then
    mv -f "$saved" "$base/previous.toml"
    link "$previous" previous
fi
echo "Active: $release"
if [[ -f "$release/auth.py" ]]; then
    echo "HTTPS on port $port, system account radxa"
else
    echo "Legacy release uses HTTP and the previous pairing code"
fi
systemctl is-enabled clickcamera.service
systemctl is-active clickcamera.service
