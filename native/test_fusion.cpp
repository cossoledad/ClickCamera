// Regression: a small textured surface and a distant wall share a model level.
// No camera, accelerator or ONNX model is required.
#include "depth.hpp"
#include <cmath>
#include <iostream>

namespace {
enum class Pattern { Wall, Surface, Edge, Isolated };

cv::Mat1f run(Pattern pattern, cv::Size size = {}) {
    constexpr int side = 760;
    cv::Mat1f level(side, side);
    click::Anchors matches{cv::Mat1f(side, side, 0.f), cv::Mat1f(side, side, 0.f), 4};
    for (int y = 0; y < side; ++y) {
        for (int x = 0; x < side; ++x) {
            float u = x < 380 ? .2f : (x - 380) / 379.f;
            level(y, x) = u;
            if (x % 4 || y % 4) continue;
            int dx = std::abs(x - 200), dy = std::abs(y - 380);
            bool local = dx < 60 && dy < 80;
            bool surface = (pattern == Pattern::Surface && dx <= 18 && dy <= 32) ||
                           (pattern == Pattern::Edge && dx == 0 && dy <= 32) ||
                           (pattern == Pattern::Isolated && dx <= 4 && dy == 0);
            if (!surface && (local || x % 8 || y % 8)) continue;
            matches.depth(y, x) = surface ? 2.2f : 4.f * std::exp(-u);
            matches.score(y, x) = .98f;
        }
    }
    click::Result result;
    if (size.empty()) click::fuse(level, matches, result);
    else click::fuse(level, matches, result, size);
    return result.z;
}
}

int main() {
    for (cv::Size size : {cv::Size(1920, 1080), cv::Size(640, 480)}) {
        auto z = run(Pattern::Surface, size);
        if (z.size() != size || std::abs(z(size.height / 2, size.width * 200 / 760) - 2.2f) > .1f)
            return 1;
    }
    for (Pattern pattern : {Pattern::Wall, Pattern::Surface, Pattern::Edge, Pattern::Isolated}) {
        auto z = run(pattern);
        float target = pattern == Pattern::Surface ? 2.2f : 4.f * std::exp(-.2f);
        std::cout << "center " << z(760, 400) << " target " << target << '\n';
        if (!cv::checkRange(z, true, nullptr, .01, 10.) ||
            std::abs(z(760, 400) - target) > .1f ||
            std::abs(z(760, 120) - 4.f * std::exp(-.2f)) > .1f)
            return 1;
    }
}
