// Minimal Linux benchmark bridge to the existing native stereo and fusion code.
// Each probe process owns one frame. It can run stereo while Python calls ORT.
#include "depth.hpp"
#include <opencv2/imgcodecs.hpp>
#include <opencv2/imgproc.hpp>
#include <cstdio>

namespace click {
Anchors sparse(const cv::Mat3b &, const Geometry &, double &);
}
namespace {
cv::Mat3b pair;
int viewWidth;
click::Anchors matches;
double dispatchMs;
int accepted;
std::unique_ptr<click::Geometry> camera;
template <typename F> int checked(F fn) {
    try {
        fn();
        return 0;
    } catch (const std::exception &ex) {
        std::fprintf(stderr, "%s\n", ex.what());
        return 1;
    }
}
} // namespace
extern "C" int read_pair(const char *file) {
    return checked([&] {
        cv::setNumThreads(4);
        camera = std::make_unique<click::Geometry>("fit.json");
        pair = cv::imread(file, cv::IMREAD_COLOR);
        viewWidth = 1520;
        if (pair.size() != cv::Size(3040, 1520))
            throw std::runtime_error("Expected a 3040 x 1520 stereo pair");
        if (cv::norm(pair.colRange(0, 1520), pair.colRange(1520, 3040), cv::NORM_INF) == 0)
            throw std::runtime_error("Duplicate views");
    });
}
// The caller serializes captures. Only stereo_frame and resize_left may overlap.
extern "C" int load_frame(unsigned char *data, int n, int width, int height, int stereo) {
    return checked([&] {
        cv::setNumThreads(4);
        cv::Mat bytes(1, n, CV_8U, data);
        auto image = cv::imdecode(bytes, cv::IMREAD_COLOR);
        if (image.size() != cv::Size(width, height))
            throw std::runtime_error("Invalid JPEG size");
        if (stereo && image.size() != cv::Size(3040, 1520))
            throw std::runtime_error("Unsupported stereo geometry");
        if (stereo && !camera) camera = std::make_unique<click::Geometry>("fit.json");
        pair = image;
        viewWidth = stereo ? width / 2 : width;
        accepted = 0;
    });
}
extern "C" int stereo_frame(int grid) {
    return checked([&] {
        dispatchMs = 0;
        if (grid == 0) {
            if (cv::norm(pair.colRange(0, 1520), pair.colRange(1520, 3040), cv::NORM_INF) == 0)
                throw std::runtime_error("Duplicate views");
            matches = click::sparse(pair, *camera, dispatchMs);
        } else
            matches = click::stereo(pair.colRange(0, 1520), pair.colRange(1520, 3040), *camera, grid);
    });
}
extern "C" int resize_left(float *rgb) {
    return checked([&] {
        cv::Mat3b small;
        cv::resize(pair.colRange(0, viewWidth), small, {518, 518}, 0, 0, cv::INTER_CUBIC);
        cv::cvtColor(small, small, cv::COLOR_BGR2RGB);
        cv::Mat3f target(518, 518, reinterpret_cast<cv::Vec3f *>(rgb));
        small.convertTo(target, CV_32F, 1. / 255);
    });
}
extern "C" int fusion_frame(float *depth, int side, float *z) {
    return checked([&] {
        cv::Mat1f relative;
        cv::resize(cv::Mat1f(side, side, depth), relative, {760, 760}, 0, 0, cv::INTER_CUBIC);
        click::Result result;
        click::fuse(relative, matches, result);
        accepted = cvRound(result.support * 760 * 760);
        result.z.copyTo(cv::Mat1f(1520, 1520, z));
    });
}
extern "C" int accepted_count() { return accepted; }
extern "C" double gpu_ms() { return dispatchMs; }
