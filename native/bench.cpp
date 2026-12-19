#include "depth.hpp"
#include <opencv2/imgcodecs.hpp>
#include <algorithm>
#include <array>
#include <iostream>
#include <iomanip>
#include <fstream>
using namespace click;
int wmain(int argc, wchar_t **argv) {
    if (argc < 2 || argc > 4) {
        std::cerr << "DepthBench <stereo.jpg> [warm_iterations=10] [output_directory]\n";
        return 2;
    }
    try {
        int repeats = argc > 2 ? std::stoi(argv[2]) : 10;
        if (repeats < 1 || repeats > 10000)
            throw std::runtime_error("Use 1..10000 iterations");
        auto t = Clock::now();
        Engine engine(executableDir());
        double load = elapsed(t);
        t = Clock::now();
        auto pair = readPair(argv[1]);
        std::cout << std::fixed << std::setprecision(2) << "load_ms=" << load
                  << " read_decode_ms=" << elapsed(t) << "\n"
                  << "run,stereo_ms,mono_ms,fuse_ms,depth_ms,color_ms,total_ms\n";
        Result result;
        std::vector<std::array<double, 6>> times;
        auto print = [](auto name, auto row) {
            std::cout << name;
            for (auto value : row)
                std::cout << "," << value;
            std::cout << std::endl;
        };
        for (int i = 0; i <= repeats; i++) {
            auto frame = Clock::now();
            result = engine.run(pair);
            auto m = result.ms;
            std::array row{m.stereo, m.mono, m.fusion, m.compute, m.color, elapsed(frame)};
            if (i)
                times.push_back(row);
            print(i ? std::to_string(i) : "first", row);
        }
        std::array<double, 6> p50{}, p95{};
        for (size_t i = 0; i < p50.size(); ++i) {
            std::sort(times.begin(), times.end(), [i](auto &a, auto &b) { return a[i] < b[i]; });
            p50[i] = .5 * (times[(repeats - 1) / 2][i] + times[repeats / 2][i]);
            p95[i] = times[size_t(std::ceil(repeats * .95)) - 1][i];
        }
        print("p50", p50);
        print("p95", p95);
        std::cout << "stereo_support=" << result.support * 100 << "%\n";
        if (result.z.size() != cv::Size(1520, 1520) ||
            !cv::checkRange(result.z, true, nullptr, .01, 65.535))
            throw std::runtime_error("Invalid depth values");
        if (argc == 4) {
            Path dir(argv[3]);
            std::filesystem::create_directories(dir);
            auto save = [&](const Path &name, const cv::Mat &img) {
                std::vector<uchar> bytes;
                std::ofstream file(dir / name, std::ios::binary);
                if (!cv::imencode(".png", img, bytes) ||
                    !file.write(reinterpret_cast<char *>(bytes.data()), bytes.size()))
                    throw std::runtime_error("Cannot save PNG");
            };
            cv::Mat mm;
            result.z.convertTo(mm, CV_16U, 1000);
            save("Z_mm.png", mm);
            save("depth_color.png", result.color);
        }
        return 0;
    } catch (const std::exception &e) {
        std::cerr << e.what() << "\n";
        return 1;
    }
}
