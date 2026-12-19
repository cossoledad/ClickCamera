#include "depth.hpp"
#include <opencv2/imgproc.hpp>
#include <algorithm>
#include <array>
#include <numeric>

using namespace cv;
namespace click {
namespace {
constexpr int bins = 24;
using Values = std::vector<double>;
double percentile(std::vector<float> &v, double q = .5) {
    double i = q * (v.size() - 1);
    auto p = v.begin() + size_t(i);
    std::nth_element(v.begin(), p, v.end());
    double a = *p;
    if (i == size_t(i))
        return a;
    return std::lerp(a, double(*std::min_element(p + 1, v.end())), i - size_t(i));
}

// Pool adjacent violations so nearer model levels never produce larger Z.
Values decreasing(Values data, const Values &weights) {
    struct Block {
        double y, w;
        size_t n;
    };
    std::vector<Block> blocks;
    for (size_t i = 0; i < data.size(); i++) {
        blocks.push_back({data[i], weights[i], 1});
        while (blocks.size() > 1 && blocks.back().y > blocks[blocks.size() - 2].y) {
            auto b = blocks.back();
            blocks.pop_back();
            auto &a = blocks.back();
            a.y = (a.y * a.w + b.y * b.w) / (a.w + b.w);
            a.w += b.w;
            a.n += b.n;
        }
    }
    size_t pos = 0;
    for (auto b : blocks)
        for (size_t j = 0; j < b.n; j++)
            data[pos++] = b.y;
    return data;
}
struct Segment {
    int index;
    double fraction;
    Segment(double t, int n) {
        double i = std::clamp(t, 0., 1.) * (n - 1);
        index = std::min(int(i), n - 2);
        fraction = i - index;
    }
    double at(const double *v) const { return std::lerp(v[index], v[index + 1], fraction); }
};

// Robust fit of a uniformly sampled log-depth curve with a second-difference penalty.
Values fitCurve(const Values &centers, const Values &medians, const Values &weights) {
    double a = centers.front(), b = centers.back();
    auto initial = decreasing(medians, weights);
    Values q(bins);
    for (int i = 0; i < bins; i++) {
        double x = std::lerp(a, b, double(i) / (bins - 1));
        size_t j =
            std::min(size_t(std::upper_bound(centers.begin(), centers.end(), x) - centers.begin()),
                     centers.size() - 1);
        q[i] =
            std::lerp(initial[j - 1], initial[j], (x - centers[j - 1]) / (centers[j] - centers[j - 1]));
    }
    Mat1d penalty(bins, bins, 0.);
    constexpr double diff[] = {3, -6, 3};
    for (int i = 0; i < bins - 2; i++)
        for (int j = 0; j < 3; j++)
            for (int k = 0; k < 3; k++)
                penalty(i + j, i + k) += diff[j] * diff[k];
    for (int iter = 0; iter < 40; iter++) {
        Mat1d h = penalty.clone(), g(bins, 1, 0.), next;
        for (size_t j = 0; j < centers.size(); j++) {
            Segment s((centers[j] - a) / (b - a), bins);
            double r = (s.at(q.data()) - medians[j]) / .05;
            double w = weights[j] / (40 * std::sqrt(1 + r * r));
            double c[] = {1 - s.fraction, s.fraction};
            for (int k = 0; k < 2; k++) {
                g(s.index + k) += w * c[k] * medians[j];
                for (int l = 0; l < 2; l++)
                    h(s.index + k, s.index + l) += w * c[k] * c[l];
            }
        }
        if (!solve(h, g, next, DECOMP_CHOLESKY))
            throw std::runtime_error("深度曲线拟合失败");
        double change = norm(next, Mat1d(bins, 1, q.data()), NORM_INF);
        std::copy_n(next.ptr<double>(), bins, q.begin());
        if (change < 1e-8)
            break;
    }
    q = decreasing(q, Values(bins, 1.));
    double slope = std::clamp((q.front() - q.back()) / std::max(.35, b - a), 0., 1.);
    Values curve(401);
    for (int i = 0; i <= 400; i++) {
        double x = i / 400.;
        curve[i] = Segment((x - a) / (b - a), bins).at(q.data()) +
                   slope * (std::clamp(a - x, 0., .15) - std::clamp(x - b, 0., .15));
    }
    Mat1d row(1, 401, curve.data());
    GaussianBlur(row, row, {97, 1}, 12, 0, BORDER_REPLICATE);
    return curve;
}
void checkCount(int n, int minimum) {
    if (n < minimum)
        throw std::runtime_error("可靠双目匹配不足，无法估计距离。请检查左右图顺序及纹理。");
}
struct Sample {
    int x, y;
    float target;
};
Values calibrate(const Mat1f &level, const Anchors &a, std::vector<Sample> &samples) {
    const int area = a.spacing * a.spacing;
    Mat1f count;
    if (area == 1) {
        Mat1b valid = a.depth > 0;
        Mat1f mask;
        valid.convertTo(mask, CV_32F, 1. / 255);
        blur(mask, count, {7, 7});
    }
    struct Bin {
        std::vector<float> levels, targets;
    };
    std::array<Bin, bins> groups;
    for (int y = 0; y < level.rows; y++)
        for (int x = 0; x < level.cols; x++) {
            if (a.depth(y, x) <= 0 || (area == 1 && count(y, x) <= .22f) || a.score(y, x) <= .7f)
                continue;
            float l = level(y, x), t = std::log(a.depth(y, x));
            auto &group = groups[std::min(int(l * bins), bins - 1)];
            group.levels.push_back(l);
            group.targets.push_back(t);
            samples.push_back({x, y, t});
        }
    checkCount(int(samples.size()), std::max(80, 250 / area));
    Values centers, medians, weights;
    for (auto &g : groups) {
        if (g.targets.size() < size_t(std::max(6, 65 / area)))
            continue;
        double m = percentile(g.targets);
        for (auto &t : g.targets)
            t = float(std::abs(t - m));
        double mad = percentile(g.targets);
        if (mad > .18)
            continue;
        centers.push_back(percentile(g.levels));
        medians.push_back(m);
        weights.push_back(std::min(10., std::sqrt(g.targets.size() * area / 100.)) / (.03 + mad));
    }
    if (weights.size() >= 2)
        return fitCurve(centers, medians, weights);
    if (area > 1)
        throw std::runtime_error("可靠稀疏点的深度分布不足，建议使用 SGBM");
    std::vector<float> targets;
    for (auto s : samples)
        targets.push_back(s.target);
    return Values(401, percentile(targets));
}

// Two channels carry weight and weighted residual. Blur in x, y and relative depth.
struct Grid {
    static constexpr int side = 77, slices = 49;
    Mat_<Vec2f> data = Mat_<Vec2f>(slices, side *side, Vec2f(0, 0));
    void smooth() {
        for (int i = 0; i < slices; i++) {
            Mat plane(side, side, CV_32FC2, data.ptr(i));
            GaussianBlur(plane, plane, {29, 29}, 3.5, 3.5, BORDER_CONSTANT);
        }
        GaussianBlur(data, data, {1, 15}, 1.8, 1.8, BORDER_CONSTANT);
    }
    Vec2f sample(float x, float y, float z) const {
        int i = int(x), j = int(y), k = std::min(int(z), slices - 2);
        float u = x - i, v = y - j, t = z - k;
        auto plane = [&](int s) {
            auto p = data[s] + j * side + i;
            return (p[0] * (1 - u) + p[1] * u) * (1 - v) + (p[side] * (1 - u) + p[side + 1] * u) * v;
        };
        return plane(k) * (1 - t) + plane(k + 1) * t;
    }
};
} // namespace

void fuse(const Mat1f &relative, const Anchors &a, Result &result) {
    std::vector<float> values(relative.begin(), relative.end());
    double lo = percentile(values, .0005), hi = percentile(values, .9995);
    Mat1f level(relative.size()), model(relative.size());
    double span = std::max(hi - lo, 1e-5);
    for (int y = 0; y < level.rows; y++)
        for (int x = 0; x < level.cols; x++)
            level(y, x) = float(std::clamp((relative(y, x) - lo) / span, 0., 1.));
    std::vector<Sample> samples;
    auto curve = calibrate(level, a, samples);
    for (int y = 0; y < level.rows; y++)
        for (int x = 0; x < level.cols; x++)
            model(y, x) = float(Segment(level(y, x), 401).at(curve.data()));
    Grid grid;
    int good = 0;
    for (auto [x, y, t] : samples) {
        float d = t - model(y, x);
        if (std::abs(d) >= .21f)
            continue;
        float c = a.score(y, x), r = d / .095f, w = a.spacing * a.spacing * c * c / (1 + r * r);
        grid.data(cvRound(level(y, x) * 48), cvRound(y / 10.f) * Grid::side + cvRound(x / 10.f)) +=
            Vec2f(w, w * d);
        ++good;
    }
    checkCount(good, std::max(60, 200 / (a.spacing * a.spacing)));
    result.support = double(good) / level.total();
    grid.smooth();
    parallel_for_(Range(0, level.rows), [&](const Range &rows) {
        for (int y = rows.start; y < rows.end; y++)
            for (int x = 0; x < level.cols; x++) {
                auto v = grid.sample(x / 10.f, y / 10.f, level(y, x) * 48);
                model(y, x) += v[1] / (v[0] + .45f);
            }
    });
    exp(model, model);
    resize(model, result.z, {1520, 1520}, 0, 0, INTER_LINEAR);
}
} // namespace click
