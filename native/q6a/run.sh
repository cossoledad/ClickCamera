#!/usr/bin/env bash
# Run from the Q6A test directory, not from the Windows source tree.
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONPATH="$PWD/py"
export LD_LIBRARY_PATH="$PWD/py/onnxruntime_qnn"
export ADSP_LIBRARY_PATH="$LD_LIBRARY_PATH"
export CDSP_LIBRARY_PATH="$ADSP_LIBRARY_PATH"
export OPENBLAS_NUM_THREADS=1
export VK_DRIVER_FILES=/usr/share/vulkan/icd.d/freedreno_icd.json
ulimit -c 0

action=${1:-htp}
if (($#)); then shift; fi
case "$action" in
  build)
    opts=(-std=c++20 -O3 -pthread -Wno-deprecated-enum-enum-conversion)
    read -ra cv <<< "$(pkg-config --cflags --libs opencv4)"
    for pass in DESCRIBE SEARCH REFINE; do
      glslc -O -D"$pass" sparse.comp -o "$pass.spv"
    done
    g++ "${opts[@]}" -fPIC -shared probe.cpp sparse.cpp stereo.cpp fusion.cpp -o probe.so "${cv[@]}" -lvulkan
    g++ "${opts[@]}" check_sparse.cpp ./probe.so -o check_sparse "${cv[@]}"
    glslc -O cost.comp -o cost.spv
    g++ "${opts[@]}" cost.cpp stereo.cpp -o cost "${cv[@]}" -lvulkan ;;
  htp) exec python3 -u qnn.py rhs --cache "$@" ;;
  hybrid) exec taskset -c 4-7 python3 -u qnn.py htp "$@" ;;
  cpu) exec taskset -c 4-7 python3 -u infer.py ort "$@" ;;
  gpu) exec taskset -c 4-7 ./cost ;;
  check) exec taskset -c 4-7 ./check_sparse ;;
  stereo) exec taskset -c 4-7 python3 -u stereo_bench.py "$@" ;;
  depth) exec python3 -u pipeline.py --cache "$@" ;;
  *) echo "Expected: build | htp | hybrid | cpu | gpu | check | stereo | depth" >&2; exit 2 ;;
esac
