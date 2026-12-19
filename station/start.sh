#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
export PYTHONPATH="$PWD/rtc:$PWD/py" OPENBLAS_NUM_THREADS=1
export LD_LIBRARY_PATH="$PWD/py/onnxruntime_qnn"
export ADSP_LIBRARY_PATH="$LD_LIBRARY_PATH" CDSP_LIBRARY_PATH="$LD_LIBRARY_PATH"
export VK_DRIVER_FILES=/usr/share/vulkan/icd.d/freedreno_icd.json
exec taskset -c 4-7 python3 -u -B server.py "$@"
