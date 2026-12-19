// Numerical sanity check. The synthetic planes exercise stereo geometry alone,
// independent of scene semantics and the NPU.
#include "depth.hpp"
#include <opencv2/imgproc.hpp>
#include <algorithm>
#include <iostream>

namespace click {
Anchors sparse(const cv::Mat3b &, const Geometry &, double &);
}

int main() try {
    using namespace cv;
    setNumThreads(4);
    click::Geometry camera("fit.json");
    Mat3b pair(1520, 3040);
    Mat left = pair.colRange(0, 1520), right = pair.colRange(1520, 3040);
    RNG rng(999);
    double ms = 0;
    left.setTo(Scalar::all(110));
    right.setTo(Scalar::all(140));
    auto blank = click::sparse(pair, camera, ms);
    CV_Assert(countNonZero(blank.depth) == 0);
    std::cout << "Uniform image: 0 points\n";
    for (auto frame : {left, right}) {
        Mat3b small(380, 380);
        rng.fill(small, RNG::UNIFORM, 10, 240);
        resize(small, frame, frame.size(), 0, 0, INTER_CUBIC);
    }
    auto mismatch = click::sparse(pair, camera, ms);
    int n = countNonZero(mismatch.depth);
    std::cout << "Unrelated images: " << n << " points\n";
    CV_Assert(n < 80);
    for (double z : {.75, 1.5, 3., 5.}) {
        auto plane = camera.left;
        plane(0, 2) -= .5 * camera.focal * camera.baseline / z;
        Matx33d drift(1, 0, 0, 0, 1, 2, 0, 0, 1);
        warpPerspective(left, right, drift * camera.right.inv() * plane, right.size(), INTER_LINEAR,
                        BORDER_REPLICATE);
        right.convertTo(right, -1, .92, 7);
        auto a = click::sparse(pair, camera, ms);
        std::vector<double> diff;
        for (float v : a.depth)
            if (v > 0)
                diff.push_back(1000 * std::abs(z - v));
        std::sort(diff.begin(), diff.end());
        CV_Assert(diff.size() > 100);
        auto p95 = diff[diff.size() * 95 / 100];
        std::cout << "Z=" << z << "m points=" << diff.size() << " median_mm=" << diff[diff.size() / 2]
                  << " p95_mm=" << p95 << std::endl;
        CV_Assert(p95 < z * 25);
    }
    return 0;
} catch (const std::exception &e) {
    std::cerr << e.what() << std::endl;
    return 1;
}
