#include "depth.hpp"
#if CV_VERSION_MAJOR >= 5
#include <opencv2/geometry/3d.hpp>
#include <opencv2/features.hpp>
#include <opencv2/stereo.hpp>
#else
#include <opencv2/calib3d.hpp>
#include <opencv2/features2d.hpp>
#endif
#include <opencv2/imgproc.hpp>
#include <algorithm>
#include <fstream>
#include <future>

using namespace cv;
namespace click {
#ifdef FAST_SGBM
void fastMatch(const Mat &, const Mat &, Mat &, const StereoSGBM &);
#endif
Geometry::Geometry(const Path &fit) {
    std::ifstream file(fit);
    if (!file)
        throw std::runtime_error("找不到 fit.json");
    std::string json(std::istreambuf_iterator<char>(file), {});
    FileStorage fs(json, FileStorage::READ | FileStorage::MEMORY | FileStorage::FORMAT_JSON);
    auto read = [&](const char *key, int n) {
        auto node = fs[key];
        if (!node.isSeq() || node.size() != size_t(n))
            throw std::runtime_error("fit.json 参数不完整");
        Vec3d v{};
        for (int i = 0; i < n; ++i)
            v[i] = double(node[i]);
        return v;
    };
    auto f = read("focal_left_and_right_minus_left_px", 2);
    auto l = read("principal_left_xy_px", 2), r = read("principal_right_xy_px", 2);
    auto C = read("right_center_left_m", 3);
    Matx33d R;
    Rodrigues(read("left_to_right_rotvec_rad", 3), R);
    focal = f[0];
    cx = l[0];
    cy = l[1];
    baseline = norm(C);
    if (!(focal > 0 && baseline > 0))
        throw std::runtime_error("相机参数无效");
    Matx33d K(focal, 0, cx, 0, focal, cy, 0, 0, 1);
    double fx = focal + f[1];
    Matx33d J(fx, 0, r[0], 0, fx, r[1], 0, 0, 1);
    Vec3d u = C / baseline, v = normalize(Vec3d(0, 0, 1).cross(u)), w = u.cross(v);
    Matx33d D(u[0], u[1], u[2], v[0], v[1], v[2], w[0], w[1], w[2]);
    Matx33d A(focal / 2, 0, 380, 0, focal / 2, 380, 0, 0, 1);
    left = A * D * K.inv();
    right = A * D * R.t() * J.inv();
    auto correction = fs["rectified_vertical_px"];
    if (!correction.empty()) {
        // Raw left-minus-right y in full-size pixels, expressed in the
        // rectified right coordinates and disparity. Split the disparity
        // term between views so that x and the metric scale stay fixed.
        if (!correction.isSeq() || correction.size() != 4)
            throw std::runtime_error("Invalid vertical calibration");
        const double a = double(correction[0]), b = double(correction[1]);
        const double c = double(correction[2]), d = double(correction[3]);
        Matx33d L(1, 0, 0, -d / 200, 1, d * 380 / 200, 0, 0, 1);
        Matx33d H(1, 0, 0, b / 760 - d / 200, 1 + c / 760,
                  .5 * (a - b - c - .7 * d) + d * 380 / 200, 0, 0, 1);
        left = L * left;
        right = H * right;
    }
}

namespace {
struct Features {
    std::vector<KeyPoint> key;
    Mat desc;
    explicit Features(const Mat3b &image) {
        SIFT::create(0, 3, .008)->detectAndCompute(image, noArray(), key, desc);
    }
};
double median(std::vector<double> &v) {
    std::sort(v.begin(), v.end());
    return .5 * (v[v.size() / 2] + v[(v.size() - 1) / 2]);
}
// Fit vertical error versus position and disparity using Cauchy weights.
Vec4d alignment(const Mat3b &left, const Mat3b &right) {
    auto job = std::async(std::launch::async, [&] { return Features(left); });
    Features b(right), a = job.get();
    if (a.desc.empty() || b.desc.rows < 2)
        return {};
    std::vector<std::vector<DMatch>> pairs;
    BFMatcher::create()->knnMatch(a.desc, b.desc, pairs, 2);
    std::vector<Vec4d> rows;
    std::vector<double> dy;
    for (auto &pair : pairs) {
        if (pair.size() < 2 || pair[0].distance >= .81 * pair[1].distance)
            continue;
        Point2d xy = a.key[pair[0].queryIdx].pt;
        Point2d d = xy - Point2d(b.key[pair[0].trainIdx].pt);
        if (d.x <= 20 || std::abs(d.y) >= 12)
            continue;
        rows.emplace_back(1., (xy.x - 380) / 380, (xy.y - 380) / 380, (d.x - 70) / 100);
        dy.push_back(d.y);
    }
    if (rows.size() < 14)
        return {};
    Vec4d p{};
    auto weight = [](double r) { return 1 / (1 + r * r / .64); };
    for (int n = 0; n < 60; ++n) {
        Matx44d h{};
        Vec4d g{};
        for (int i = 0; i < 4; i++)
            h(i, i) = weight(p[i] / .65) / (.65 * .65);
        for (size_t i = 0; i < rows.size(); i++) {
            auto arow = rows[i];
            double w = weight(arow.dot(p) - dy[i]);
            g += arow * (w * dy[i]);
            h += arow * arow.t() * w;
        }
        Vec4d next = h.solve(g, DECOMP_CHOLESKY);
        for (auto &x : next.val)
            x = std::clamp(x, -3.5, 3.5);
        auto change = norm(p - next);
        p = next;
        if (change < 1e-7)
            break;
    }
    std::vector<double> before, after;
    for (size_t i = 0; i < rows.size(); i++) {
        before.push_back(std::abs(dy[i]));
        after.push_back(std::abs(rows[i].dot(p) - dy[i]));
    }
    return median(after) <= std::min(1.6, .95 * median(before)) ? p : Vec4d{};
}

int minDisparity(int width) { return 23 * width / 760; }

Mat1f disparity(Mat1b a, Mat1b b, bool reverse) {
    const int lo = minDisparity(a.cols);
    const int span = 16 * ((33 * a.cols + 759) / 760), pad = lo + span;
    auto padded = [&](Mat1b src) {
        Mat1b tmp, out;
        if (reverse)
            flip(src, tmp, 1);
        else
            tmp = src;
        copyMakeBorder(tmp, out, 0, 0, pad, 0, BORDER_REPLICATE);
        return out;
    };
    Mat raw;
    auto matcher =
        StereoSGBM::create(lo, span, 5, 200, 1300, 2, 31, 10, 60, 2, StereoSGBM::MODE_SGBM_3WAY);
#ifdef FAST_SGBM
    if (checkHardwareSupport(CV_CPU_AVX2))
        fastMatch(padded(a), padded(b), raw, *matcher);
    else
#endif
        matcher->compute(padded(a), padded(b), raw);
    Mat1f result;
    raw.colRange(pad, raw.cols).convertTo(result, CV_32F, 1. / 16);
    if (reverse)
        flip(result, result, 1);
    return result;
}
Mat1b enhance(const Mat3b &src) {
    Mat1b gray, dst;
    cvtColor(src, gray, COLOR_BGR2GRAY);
    createCLAHE(2, {10, 10})->apply(gray, dst);
    return dst;
}
Mat1f box(const Mat &src) {
    Mat1f out;
    blur(src, out, {11, 11});
    return out;
}
struct Matches {
    Mat1f disp, score;
};
Matches match(Mat3b left, Mat3b right, Vec4d p, int grid) {
    Size size = left.size();
    Mat1f x(size), y(size), offset(size);
    for (int j = 0; j < size.height; j++)
        for (int i = 0; i < size.width; i++) {
            x(j, i) = float(i);
            y(j, i) = float(j);
            offset(j, i) = float(p[3] * (i - 380) / 100);
        }
    if (norm(p) > 0) {
        Mat3b l, r;
        remap(left, l, x, y + offset, INTER_LINEAR);
        remap(right, r, x,
              y + offset - p[0] - (x - 380) * (p[1] / 380) - (y - 380) * (p[2] / 380) + .7 * p[3],
              INTER_LINEAR);
        left = l;
        right = r;
    }
    // Optional Q6A experiment: reduce matching only. Alignment, fusion and Z
    // projection always use the original rectified coordinates.
    if (grid != size.width) {
        Mat3b l, r;
        resize(left, l, {grid, grid}, 0, 0, INTER_AREA);
        resize(right, r, {grid, grid}, 0, 0, INTER_AREA);
        left = l;
        right = r;
    }
    auto a = enhance(left), b = enhance(right);
    auto job = std::async(std::launch::async, [&] { return disparity(b, a, true); });
    auto dl = disparity(a, b, false);
    Mat1f back, t, tr;
    Mat1b warped;
    Rect roi(0, 0, grid, grid);
    Mat1f rightX = x(roi) - dl;
    remap(b, warped, rightX, y(roi), INTER_LINEAR);
    a.convertTo(t, CV_32F);
    warped.convertTo(tr, CV_32F);
    Mat1f ml = box(t), mr = box(tr);
    Mat1f vl = box(t.mul(t)) - ml.mul(ml), vr = box(tr.mul(tr)) - mr.mul(mr);
    Mat1f cov = box(t.mul(tr)) - ml.mul(mr);
    remap(job.get(), back, rightX, y(roi), INTER_LINEAR);
    Mat1f score(a.size(), 0.f);
    const auto lo = minDisparity(grid);
    for (int j = 0; j < grid; j++)
        for (int i = 0; i < grid; i++) {
            float d = dl(j, i);
            if (d <= lo || i - d <= 7 || std::abs(d - back(j, i)) >= 1.6f || vl(j, i) <= 20)
                continue;
            float c = cov(j, i) / std::sqrt(std::max(vl(j, i) * vr(j, i), 1.f));
            if (c > .66f)
                score(j, i) = std::min(c, 1.f);
        }
    if (grid != size.width) {
        resize(dl, dl, size, 0, 0, INTER_NEAREST_EXACT);
        resize(score, score, size, 0, 0, INTER_NEAREST_EXACT);
        dl *= double(size.width) / grid;
    }
    if (p[3] == 0)
        return {dl, score};
    Matches out;
    remap(dl, out.disp, x, y - offset, INTER_NEAREST);
    remap(score, out.score, x, y - offset, INTER_NEAREST);
    return out;
}
} // namespace
Anchors stereo(const Mat3b &left, const Mat3b &right, const Geometry &camera, int grid) {
    CV_Assert(grid >= 192 && grid <= 760);
    Mat3b l, r;
    warpPerspective(left, l, camera.left, {760, 760});
    warpPerspective(right, r, camera.right, {760, 760});
    auto base = std::async(std::launch::async, [&] { return match(l, r, {}, grid); });
    auto p = alignment(l, r);
    Matches corrected;
    if (norm(p) > 0)
        corrected = match(l, r, p, grid);
    auto best = base.get();
    if (!corrected.score.empty()) {
        Mat1b better = corrected.score > best.score;
        corrected.disp.copyTo(best.disp, better);
        corrected.score.copyTo(best.score, better);
    }
    // Restore original left-camera coordinates and convert disparity to axial metres.
    auto H = camera.left * Matx33d(2, 0, 0, 0, 2, 0, 0, 0, 1);
    Anchors out;
    warpPerspective(best.disp, out.depth, H, l.size(), WARP_INVERSE_MAP | INTER_NEAREST);
    warpPerspective(best.score, out.score, H, l.size(), WARP_INVERSE_MAP | INTER_NEAREST);
    for (int y = 0; y < l.rows; y++)
        for (int x = 0; x < l.cols; x++) {
            auto &d = out.depth(y, x);
            if (d > 0)
                d = float(.5 * camera.focal * camera.baseline /
                          (d * (H(2, 0) * x + H(2, 1) * y + H(2, 2))));
        }
    return out;
}
} // namespace click
