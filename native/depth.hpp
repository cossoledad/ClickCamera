#pragma once
#include <opencv2/core.hpp>
#include <chrono>
#include <filesystem>
#include <memory>

namespace click {
using Path = std::filesystem::path;
using Clock = std::chrono::steady_clock;
inline double elapsed(Clock::time_point t) {
    return std::chrono::duration<double, std::milli>(Clock::now() - t).count();
}
struct Timing {
    double stereo{}, mono{}, fusion{}, compute{}, color{};
};
struct Result {
    cv::Mat1f z;
    cv::Mat3b color;
    double low{}, high{}, support{};
    Timing ms;
};
Path executableDir();
cv::Mat3b palette();
cv::Mat3b readPair(const Path &path);

class Engine {
    struct Impl;
    std::unique_ptr<Impl> impl;

  public:
    explicit Engine(const Path &assets);
    ~Engine();
    Result run(const cv::Mat3b &pair);
    double distance(int x, int y, float z) const;
};

struct Geometry {
    cv::Matx33d left, right;
    double focal, cx, cy, baseline;
    explicit Geometry(const Path &fit);
};
struct Anchors {
    cv::Mat1f depth, score;
    int spacing = 1; // Sparse points have already passed an explicit neighbour check.
};
Anchors stereo(const cv::Mat3b &left, const cv::Mat3b &right, const Geometry &camera, int grid = 760);
void fuse(const cv::Mat1f &relative, const Anchors &matches, Result &result, cv::Size output = {1520, 1520});
} // namespace click
