// Standalone compute validation. Only time the disparity search on resident descriptors.
#include "depth.hpp"
#include <vulkan/vulkan.h>
#include <opencv2/imgcodecs.hpp>
#include <opencv2/imgproc.hpp>
#include <algorithm>
#include <bit>
#include <cstring>
#include <fstream>
#include <iostream>
#include <vector>

#include "compute.hpp"
constexpr int W = 380, N = W * W;
using Word = uint32_t;

void descriptors(const cv::Mat1b &src, const cv::Matx33d &H, Word *out) {
    cv::Mat1b r;
    cv::warpPerspective(src, r, cv::Matx33d(.5, 0, 0, 0, .5, 0, 0, 0, 1) * H, {W, W});
    std::fill_n(out, N, 0);
    for (int y = 2; y < W - 2; y++)
        for (int x = 2; x < W - 2; x++) {
            Word bits = 0;
            for (int v = -2; v <= 2; v++)
                for (int u = -2; u <= 2; u++)
                    bits = (bits << 1) | (r(y + v, x + u) < r(y, x));
            out[y * W + x] = bits;
        }
}

template <class F> double bench(F run) {
    std::vector<double> times;
    for (int i = 0; i <= 11; ++i) {
        auto t = click::Clock::now();
        run();
        if (i)
            times.push_back(click::elapsed(t));
    }
    std::sort(times.begin(), times.end());
    return times[5];
}

int main() try {
    cv::setNumThreads(4);
    click::Geometry camera("fit.json");
    cv::Mat1b pair = cv::imread("reference.jpg", cv::IMREAD_GRAYSCALE);
    CV_Assert(pair.size() == cv::Size(3040, 1520));
    std::vector<Word> inputs(2 * N), ref(N);
    descriptors(pair.colRange(0, 1520), camera.left, inputs.data());
    descriptors(pair.colRange(1520, 3040), camera.right, inputs.data() + N);
    double cpu = bench([&] {
        cv::parallel_for_(cv::Range(0, N), [&](const cv::Range &range) {
            for (int i = range.start; i < range.end; i++) {
                int best = 32, winner = 0;
                for (int d = 11; d <= std::min(i % W, 282); d++) {
                    int cost = std::popcount(inputs[i] ^ inputs[N + i - d]);
                    if (cost < best) {
                        best = cost;
                        winner = d;
                    }
                }
                ref[i] = winner;
            }
        });
    });

    Compute gpu(3 * N * sizeof(Word), {{"cost.spv", N}});
    auto ptr = gpu.data();
    std::memcpy(ptr, inputs.data(), 2 * N * sizeof(Word));
    std::memset(static_cast<Word *>(ptr) + 2 * N, 255, N * sizeof(Word));
    double elapsed = bench([&] { gpu.run(); });
    auto out = static_cast<Word *>(ptr) + 2 * N;
    int errors = 0;
    for (int i = 0; i < N; i++)
        errors += ref[i] != out[i];
    std::cout << "host_ms=" << cpu << " vulkan_ms=" << elapsed << " mismatches=" << errors << "/" << N
              << std::endl;
    return errors != 0;
} catch (const std::exception &e) {
    std::cerr << e.what() << std::endl;
    return 1;
}
