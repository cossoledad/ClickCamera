// UVC side-by-side camera probe. Keep disk writes out of the timed interval.
#include "uvc.hpp"
#include <opencv2/imgcodecs.hpp>
#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstring>
#include <fcntl.h>
#include <fstream>
#include <iostream>
#include <linux/videodev2.h>
#include <poll.h>
#include <stdexcept>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>
#include <vector>

using Clock = std::chrono::steady_clock;
static double ms(Clock::time_point start) {
    return std::chrono::duration<double, std::milli>(Clock::now() - start).count();
}
static double quantile(std::vector<double> data, double q) {
    if (data.empty()) return 0;
    std::sort(data.begin(), data.end());
    return data[size_t(std::ceil(data.size() * q)) - 1];
}

int main(int argc, char **argv) try {
    if (argc != 6) {
        std::cerr << "Usage: capture DEVICE FPS FRAMES raw|decode OUTPUT_PREFIX\n";
        return 2;
    }
    int fps = std::stoi(argv[2]), count = std::stoi(argv[3]);
    std::string mode = argv[4], prefix = argv[5];
    if (fps < 1 || fps > 30 || count < 2 || count > 100000 ||
        (mode != "decode" && mode != "raw")) throw std::runtime_error("Invalid arguments");
    struct Row { unsigned seq, bytes; double host, stamp, decode; bool valid; };
    std::vector<Row> rows;
    rows.reserve(count);
    std::vector<unsigned char> sample;
    cv::Mat bgr;
    {
        Camera cam(argv[1]);
        cam.start(fps);
        auto start = Clock::now();
        for (int i = -fps; i < count; ++i) {
            auto b = cam.next();
            double host = ms(start);
            auto buf = cam.buffers.at(b.index);
            auto data = static_cast<unsigned char *>(buf.ptr);
            bool ok = !(b.flags & V4L2_BUF_FLAG_ERROR) && b.bytesused <= buf.size &&
                      b.bytesused >= 4 && data[0] == 255 && data[1] == 216;
            double decode = 0;
            if (ok && mode == "decode") {
                auto t = Clock::now();
                cv::Mat jpeg(1, int(b.bytesused), CV_8U, data);
                ok = cv::imdecode(jpeg, cv::IMREAD_COLOR, &bgr).size() == cv::Size(3040, 1520);
                decode = ms(t);
            }
            if (i >= 0) {
                rows.push_back({b.sequence, b.bytesused, host,
                    b.timestamp.tv_sec * 1000. + b.timestamp.tv_usec * .001, decode, ok});
                if (ok && i == count - 1) sample.assign(data, data + b.bytesused);
            }
            cam.call(VIDIOC_QBUF, &b, "QBUF");
        }
    }
    std::vector<double> gaps, decodes;
    unsigned missing = 0, errors = 0;
    double bytes = 0;
    std::ofstream log;
    log.exceptions(std::ios::failbit | std::ios::badbit);
    log.open(prefix + ".csv");
    log << "sequence,bytes,arrival_ms,v4l2_ms,decode_ms,valid\n" << std::fixed;
    for (size_t i = 0; i < rows.size(); ++i) {
        auto &r = rows[i];
        if (i) {
            auto step = r.seq - rows[i-1].seq;
            if (!step || step > 1000000) throw std::runtime_error("Sequence reset");
            missing += step - 1;
            gaps.push_back(r.host - rows[i-1].host);
        }
        errors += !r.valid;
        bytes += r.bytes;
        if (r.decode > 0) decodes.push_back(r.decode);
        log << r.seq << ',' << r.bytes << ',' << r.host - rows[0].host << ','
            << r.stamp - rows[0].stamp << ',' << r.decode << ',' << r.valid << '\n';
    }
    log.close();
    std::cout << "mode=" << mode << " frames=" << count << " missing=" << missing
              << " invalid=" << errors << " fps=" << (count-1)*1000./(rows.back().host-rows[0].host)
              << " mean_bytes=" << bytes/count << " gap_ms_p50/p95/max=" << quantile(gaps,.5)
              << "/" << quantile(gaps,.95) << "/" << quantile(gaps,1);
    if (!decodes.empty()) std::cout << " decode_ms_p50/p95=" << quantile(decodes,.5)
                                   << "/" << quantile(decodes,.95);
    std::cout << std::endl;
    if (sample.empty()) throw std::runtime_error("No valid last frame");
    std::ofstream output;
    output.exceptions(std::ios::failbit | std::ios::badbit);
    output.open(prefix + ".jpg", std::ios::binary);
    output.write(reinterpret_cast<const char *>(sample.data()), sample.size());
    output.close();
    return errors ? 1 : 0;
} catch (const std::exception &e) {
    std::cerr << e.what() << std::endl;
    return 1;
}
