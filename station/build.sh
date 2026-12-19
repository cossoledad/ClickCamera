#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
for pass in DESCRIBE SEARCH REFINE; do
  glslc -O -D"$pass" sparse.comp -o "$pass.spv"
done
read -ra cv <<< "$(pkg-config --cflags --libs opencv4)"
g++ -std=c++20 -O3 -fPIC -shared -pthread -Wno-deprecated-enum-enum-conversion \
    camera.cpp probe.cpp sparse.cpp stereo.cpp fusion.cpp -o camera.so "${cv[@]}" -lvulkan
