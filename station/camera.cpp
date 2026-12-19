#include "uvc.hpp"
#include <opencv2/imgproc.hpp>
#include <opencv2/imgcodecs.hpp>
#include <opencv2/calib3d.hpp>
#include <chrono>
#include <memory>

// One open stream for the entire calibration burst. Never feed its frames
// through the depth model, resize the raw JPEG, or change either eye.
extern "C" Camera *burst_open(const char *device, int fps, int width, int height) try {
    auto cam = std::make_unique<Camera>(device);
    cam->start(fps, width, height);
    return cam.release();
} catch (const std::exception &e) {
    std::cerr << e.what() << std::endl;
    return nullptr;
}

extern "C" void burst_close(Camera *cam) { delete cam; }

extern "C" int burst_next(Camera *cam, unsigned char *dst, unsigned capacity,
                          unsigned *sequence, long long *stamp) try {
    auto b = cam->next();
    auto m = cam->buffers.at(b.index);
    auto p = static_cast<unsigned char *>(m.ptr);
    bool valid = !(b.flags & V4L2_BUF_FLAG_ERROR) && b.bytesused >= 4 &&
        b.bytesused <= m.size && b.bytesused <= capacity && p[0] == 255 && p[1] == 216;
    // QBUF may overwrite bytesused when returning ownership to the driver.
    int size = valid ? int(b.bytesused) : 0;
    if (size) memcpy(dst, p, size);
    *sequence = b.sequence;
    *stamp = b.timestamp.tv_sec * 1000000LL + b.timestamp.tv_usec;
    cam->call(VIDIOC_QBUF, &b, "QBUF");
    return size;
} catch (const std::exception &e) {
    std::cerr << e.what() << std::endl;
    return -1;
}

// Decode one shared half-resolution preview, without touching inference buffers.
extern "C" int live_bgr(const unsigned char *jpeg, int size, int stereo,
                        unsigned char *dst, int w, int h) try {
    cv::Mat input(1, size, CV_8U, const_cast<unsigned char *>(jpeg));
    cv::Mat pair = cv::imdecode(input, cv::IMREAD_REDUCED_COLOR_2);
    if (pair.empty() || w > pair.cols || h > pair.rows) return -1;
    cv::Mat view = pair.colRange(0, stereo ? pair.cols / 2 : pair.cols);
    cv::Mat out(h, w, CV_8UC3, dst);
    cv::resize(view, out, out.size(), 0, 0, cv::INTER_LINEAR);
    return 0;
} catch (const std::exception &) { return -1; }

extern "C" int live_jpeg(const unsigned char *src, int w, int h,
                         unsigned char *dst, int capacity) try {
    cv::Mat image(h, w, CV_8UC3, const_cast<unsigned char *>(src)), small;
    cv::resize(image, small, {}, .5, .5, cv::INTER_AREA);
    std::vector<unsigned char> out;
    if (!cv::imencode(".jpg", small, out, {cv::IMWRITE_JPEG_QUALITY, 60}) ||
        out.size() > size_t(capacity)) return -1;
    memcpy(dst, out.data(), out.size());
    return int(out.size());
} catch (const std::exception &) { return -1; }

// Fast hints only. Calibration repeats detection on both full-size images.
extern "C" int inspect_pair(const unsigned char *jpeg, int size, unsigned char *thumb,
                            int capacity, float *corners) try {
    cv::Mat input(1, size, CV_8U, const_cast<unsigned char *>(jpeg));
    cv::Mat pair = cv::imdecode(input, cv::IMREAD_REDUCED_COLOR_4);
    if (pair.size() != cv::Size(760, 380)) return -1;
    for (int eye = 0; eye < 2; ++eye) {
        cv::Mat gray, view = pair.colRange(eye * 380, (eye+1) * 380);
        cv::cvtColor(view, gray, cv::COLOR_BGR2GRAY);
        std::vector<cv::Point2f> points;
        if (cv::findChessboardCorners(gray, {6, 9}, points,
            cv::CALIB_CB_ADAPTIVE_THRESH | cv::CALIB_CB_NORMALIZE_IMAGE)) {
            int i = eye * 8;
            for (auto k : {0, 5, 53, 48}) {
                corners[i++] = points[k].x;
                corners[i++] = points[k].y;
            }
        }
    }
    std::vector<unsigned char> out;
    if (!cv::imencode(".jpg", pair, out, {cv::IMWRITE_JPEG_QUALITY, 78}) ||
        out.size() > size_t(capacity)) return -1;
    memcpy(thumb, out.data(), out.size());
    return int(out.size());
} catch (const std::exception &) { return -1; }

extern "C" int thumbnail(float *rgb, unsigned char *dst, int capacity, int width, int height) try {
    cv::Mat small, image;
    double scale = 160. / std::max(width, height);
    cv::resize(cv::Mat3f(518, 518, reinterpret_cast<cv::Vec3f *>(rgb)), small,
               {std::max(1, cvRound(width * scale)), std::max(1, cvRound(height * scale))}, 0, 0, cv::INTER_LINEAR);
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
