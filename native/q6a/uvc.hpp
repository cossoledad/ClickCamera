#pragma once
#include <cerrno>
#include <cstring>
#include <fcntl.h>
#include <iostream>
#include <linux/videodev2.h>
#include <poll.h>
#include <stdexcept>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>
#include <vector>

static void check(int rc, const char *what) {
    if (rc < 0) throw std::runtime_error(std::string(what) + ": " + strerror(errno));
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
    void start(int fps, unsigned width = 3040, unsigned height = 1520) {
        v4l2_capability caps{};
        call(VIDIOC_QUERYCAP, &caps, "QUERYCAP");
        auto flags = (caps.capabilities & V4L2_CAP_DEVICE_CAPS) ? caps.device_caps : caps.capabilities;
        if (!(flags & V4L2_CAP_VIDEO_CAPTURE) || !(flags & V4L2_CAP_STREAMING))
            throw std::runtime_error("Expected a streaming video capture node");
        v4l2_format fmt{};
        fmt.type = type;
        auto &p = fmt.fmt.pix;
        p.width = width;
        p.height = height;
        p.pixelformat = V4L2_PIX_FMT_MJPEG;
        p.field = V4L2_FIELD_NONE;
        call(VIDIOC_S_FMT, &fmt, "S_FMT");
        if (p.width != width || p.height != height || p.pixelformat != V4L2_PIX_FMT_MJPEG)
            throw std::runtime_error("Device did not accept requested MJPG resolution");
        v4l2_streamparm params{};
        params.type = type;
        auto &period = params.parm.capture.timeperframe;
        period = {1, unsigned(fps)};
        call(VIDIOC_S_PARM, &params, "S_PARM");
        std::cout << caps.card << " MJPG " << width << "x" << height << " negotiated_fps="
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
