// Compile just OpenCV 5.1's 3-way kernel for AVX2. Give each independent
// disparity pass its own four stripes, including the original overlap.
#include <immintrin.h>
#define CV_SSE3 1
#define CV_SSSE3 1
#define CV_SSE4_1 1
#define CV_SSE4_2 1
#define CV_AVX 1
#define CV_AVX2 1
#include <opencv2/stereo.hpp>
#include <opencv2/imgproc.hpp>
#include <opencv2/core/hal/intrin.hpp>
#include <future>
#include "buffer.hpp"

namespace click {
namespace {
using namespace cv;
void runStripes(const Range &range, const ParallelLoopBody &body) {
    // Two workers per pass keep all four stripes without saturating the CPU cache.
    int mid = (range.end + range.start) / 2;
    auto job = std::async(std::launch::async, [&] { body(Range(range.start, mid)); });
    body(Range(mid, range.end));
    job.get();
}
#include "sgbm.inc"
static_assert(CV_SIMD_WIDTH == 32);
} // namespace

void fastMatch(const cv::Mat &a, const cv::Mat &b, cv::Mat &out, const cv::StereoSGBM &m) {
    StereoSGBMParams params(m.getMinDisparity(), m.getNumDisparities(), m.getBlockSize(), m.getP1(),
                            m.getP2(), m.getDisp12MaxDiff(), m.getPreFilterCap(), m.getUniquenessRatio(),
                            m.getSpeckleWindowSize(), m.getSpeckleRange(), m.getMode());
    out.create(a.size(), CV_16S);
    computeDisparity3WaySGBM<4>(a, b, out, params);
    cv::medianBlur(out, out, 3);
    cv::filterSpeckles(out, (params.minDisparity - 1) * 16, params.speckleWindowSize,
                       16 * params.speckleRange);
}
} // namespace click
