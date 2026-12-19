// UVC side-by-side camera probe. Keep disk writes out of the timed interval.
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
static void check(int rc, const char *what) {
    if (rc < 0) throw std::runtime_error(std::string(what) + ": " + strerror(errno));
}
static double quantile(std::vector<double> data, double q) {
    if (data.empty()) return 0;
    std::sort(data.begin(), data.end());
    return data[size_t(std::ceil(data.size() * q)) - 1];
}

struct Camera {
    int fd;
    v4l2_buf_type type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    struct Map { void *ptr; size_t size; };
    std::vector<Map> buffers;
    bool streaming = false;
    explicit Camera(const char *path) : fd(open(path, O_RDWR | O_NONBLOCK | O_CLOEXEC)) {
        check(fd, path);
    }
    Camera(const Camera &) = delete;
    Camera &operator=(const Camera &) = delete;
    ~Camera() {
        if (streaming) ioctl(fd, VIDIOC_STREAMOFF, &type);
        for (auto m : buffers) munmap(m.ptr, m.size);
        close(fd);
    }
    void call(unsigned long op, void *arg, const char *what) {
        int rc;
        do { rc = ioctl(fd, op, arg); } while (rc < 0 && errno == EINTR);
        check(rc, what);
    }
    void start(int fps) {
        v4l2_capability caps{};
        call(VIDIOC_QUERYCAP, &caps, "QUERYCAP");
        auto flags = (caps.capabilities & V4L2_CAP_DEVICE_CAPS) ? caps.device_caps : caps.capabilities;
        if (!(flags & V4L2_CAP_VIDEO_CAPTURE) || !(flags & V4L2_CAP_STREAMING))
            throw std::runtime_error("Expected a streaming video capture node");
        v4l2_format fmt{};
        fmt.type = type;
        auto &p = fmt.fmt.pix;
        p.width = 3040;
        p.height = 1520;
        p.pixelformat = V4L2_PIX_FMT_MJPEG;
        p.field = V4L2_FIELD_NONE;
        call(VIDIOC_S_FMT, &fmt, "S_FMT");
        if (p.width != 3040 || p.height != 1520 || p.pixelformat != V4L2_PIX_FMT_MJPEG)
            throw std::runtime_error("Device did not accept 3040x1520 MJPG");
        v4l2_streamparm params{};
        params.type = type;
        auto &period = params.parm.capture.timeperframe;
        period = {1, unsigned(fps)};
        call(VIDIOC_S_PARM, &params, "S_PARM");
        std::cout << caps.card << " MJPG 3040x1520 negotiated_fps="
                  << period.denominator << "/" << period.numerator << std::endl;
        v4l2_requestbuffers req{};
        req.count = 4;
        req.type = type;
        req.memory = V4L2_MEMORY_MMAP;
        call(VIDIOC_REQBUFS, &req, "REQBUFS");
        if (req.count < 2) throw std::runtime_error("Too few buffers");
        buffers.reserve(req.count);
        for (unsigned i = 0; i < req.count; ++i) {
            v4l2_buffer b{};
            b.type = type;
            b.memory = req.memory;
            b.index = i;
            call(VIDIOC_QUERYBUF, &b, "QUERYBUF");
            auto ptr = mmap(nullptr, b.length, PROT_READ | PROT_WRITE, MAP_SHARED, fd, b.m.offset);
            if (ptr == MAP_FAILED) check(-1, "mmap");
            buffers.push_back({ptr, b.length});
            call(VIDIOC_QBUF, &b, "QBUF");
        }
        call(VIDIOC_STREAMON, &type, "STREAMON");
        streaming = true;
    }
    v4l2_buffer next() {
        pollfd event{fd, POLLIN, 0};
        int n;
        do { n = poll(&event, 1, 4000); } while (n < 0 && errno == EINTR);
        check(n, "poll");
        if (!n) throw std::runtime_error("Camera timed out after 4 s");
        v4l2_buffer b{};
        b.type = type;
        b.memory = V4L2_MEMORY_MMAP;
        call(VIDIOC_DQBUF, &b, "DQBUF");
        return b;
    }
};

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
