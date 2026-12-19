#include "uvc.hpp"
#include <opencv2/imgproc.hpp>
#include <opencv2/imgcodecs.hpp>
#include <chrono>

extern "C" int thumbnail(float *rgb, unsigned char *dst, int capacity) try {
    cv::Mat small, image;
    cv::resize(cv::Mat3f(518, 518, reinterpret_cast<cv::Vec3f *>(rgb)), small,
               {160, 160}, 0, 0, cv::INTER_LINEAR);
    small.convertTo(image, CV_8U, 255);
    cv::cvtColor(image, image, cv::COLOR_RGB2BGR);
    std::vector<unsigned char> jpg;
    if (!cv::imencode(".jpg", image, jpg, {cv::IMWRITE_JPEG_QUALITY, 82}) ||
        jpg.size() > size_t(capacity)) return 0;
    memcpy(dst, jpg.data(), jpg.size());
    return int(jpg.size());
} catch (const std::exception &) { return 0; }

// Copy exactly one JPEG before returning the kernel buffers. Opening on demand
// leaves the camera idle between shots, and prevents stale queued images.
extern "C" int snap(const char *device, int width, int height, int fps, int warm,
                    unsigned char *dst, unsigned capacity, long long *timestamp) try {
    Camera cam(device);
    cam.start(fps, width, height);
    for (int i = 0; i < warm + 4; ++i) {
        auto b = cam.next();
        auto m = cam.buffers.at(b.index);
        auto p = static_cast<unsigned char *>(m.ptr);
        if (i >= warm && !(b.flags & V4L2_BUF_FLAG_ERROR) &&
            b.bytesused >= 4 && b.bytesused <= m.size && b.bytesused <= capacity &&
            p[0] == 0xff && p[1] == 0xd8) {
            using namespace std::chrono;
            *timestamp = duration_cast<milliseconds>(system_clock::now().time_since_epoch()).count();
            memcpy(dst, p, b.bytesused);
            return int(b.bytesused);
        }
        cam.call(VIDIOC_QBUF, &b, "QBUF");
    }
    throw std::runtime_error("No valid camera frame");
} catch (const std::exception &e) {
    std::cerr << e.what() << std::endl;
    return -1;
}

extern "C" int relative_map(float *prediction, int side, unsigned short *out, int width, int height) try {
    cv::Mat1f input(side, side, prediction);
    double a, b;
    cv::minMaxLoc(input, &a, &b);
    if (b - a < 1e-6) return -1;
    cv::Mat1w small, dst(height, width, out);
    input.convertTo(small, CV_16U, -65534. / (b-a), 1. + b*65534. / (b-a));
    cv::resize(small, dst, dst.size(), 0, 0, cv::INTER_LINEAR);
    return 0;
} catch (const std::exception &) { return -1; }
