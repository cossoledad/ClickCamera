#include "depth.hpp"
#include "compute.hpp"
#include <opencv2/imgproc.hpp>

namespace click {
namespace {
constexpr int W = 760, D = 380, Q = 190;
// std430 layout in sparse.comp, including GPU-only scratch space.
struct Frame {
    uint8_t images[2][W * W];
    uint32_t descriptors[2 * D * D][4];
    int32_t proposals[Q * Q][2];
    float results[Q * Q][2];
};
static_assert(sizeof(Frame) == 2 * W * W + 2 * D * D * 16 + Q * Q * 16);
} // namespace

Anchors sparse(const cv::Mat3b &pair, const Geometry &camera, double &dispatchMs) {
    static Compute gpu(sizeof(Frame),
                       {{"DESCRIBE.spv", 2 * D * D}, {"SEARCH.spv", Q * Q}, {"REFINE.spv", Q * Q}});
    auto &frame = *static_cast<Frame *>(gpu.data());
    cv::Mat1b gray;
    const int width = pair.cols / 2;
    cv::cvtColor(pair, gray, cv::COLOR_BGR2GRAY);
    for (int eye = 0; eye < 2; eye++) {
        cv::Mat1b warped, output(W, W, frame.images[eye]);
        cv::warpPerspective(gray.colRange(eye * width, (eye + 1) * width), warped,
                            eye ? camera.right : camera.left, {W, W});
        cv::GaussianBlur(warped, output, {3, 3}, 0.8);
    }
    auto start = Clock::now();
    gpu.run();
    dispatchMs = elapsed(start);

    // A match must also agree with two nearby, independently searched samples.
    // Only store the measured point. No patch copying or synthetic matches.
    Anchors a{cv::Mat1f(W, W, 0.f), cv::Mat1f(W, W, 0.f), 4};
    const auto inv = camera.left.inv();
    for (int j = 2; j < Q - 2; ++j)
        for (int i = 2; i < Q - 2; ++i) {
            int k = j * Q + i;
            float d = frame.results[k][0], score = frame.results[k][1];
            if (d < 23 || score < .82f)
                continue;
            int agreeing = 0;
            for (int y = -2; y <= 2; y++)
                for (int x = -2; x <= 2; x++) {
                    auto q = frame.results[k + y * Q + x];
                    if ((x || y) && std::abs(q[0] - d) < 2.f + .025f * d)
                        ++agreeing;
                }
            if (agreeing < 2)
                continue;
            auto p = inv * cv::Vec3d(i * 4, j * 4, 1);
            if (p[2] <= 0)
                continue;
            int x = cvRound((double(W) / width) * p[0] / p[2]);
            int y = cvRound((double(W) / pair.rows) * p[1] / p[2]);
            if (x < 0 || y < 0 || x >= W || y >= W)
                continue;
            a.depth(y, x) = float(.5 * camera.focal * camera.baseline * p[2] / d);
            a.score(y, x) = score;
        }
    return a;
}
} // namespace click
