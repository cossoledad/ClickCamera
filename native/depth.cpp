#include "depth.hpp"
#include <onnxruntime_cxx_api.h>
#include <opencv2/imgproc.hpp>
#include <opencv2/imgcodecs.hpp>
#include <windows.h>
#include <fstream>
#include <future>
#include <algorithm>

using namespace cv;
namespace click {
Path executableDir() {
    std::wstring buf(32768, 0);
    auto size = GetModuleFileNameW(nullptr, buf.data(), static_cast<DWORD>(buf.size()));
    if (!size || size == buf.size())
        throw std::runtime_error("无法定位程序目录");
    buf.resize(size);
    return Path(buf).parent_path();
}
Mat3b readPair(const Path &path) {
    std::ifstream file(path, std::ios::binary | std::ios::ate);
    auto length = file.tellg();
    if (length <= 0 || length > 64 * 1024 * 1024)
        throw std::runtime_error("无法读取图片，或文件大于 64 MB");
    std::vector<uchar> bytes(static_cast<size_t>(length));
    file.seekg(0);
    if (!file.read(reinterpret_cast<char *>(bytes.data()), length))
        throw std::runtime_error("读取图片失败");
    Mat img = imdecode(bytes, IMREAD_COLOR);
    if (img.size() != Size(3040, 1520))
        throw std::runtime_error("请选择 3040 × 1520 的左右并排双目图");
    if (norm(img.colRange(0, 1520), img.colRange(1520, 3040), NORM_INF) == 0)
        throw std::runtime_error("左右图相同，无法计算视差");
    return img;
}

struct Engine::Impl {
    Geometry camera;
    Ort::Env env{ORT_LOGGING_LEVEL_ERROR, "ClickCamera"};
    Ort::Session session{nullptr};
    Ort::MemoryInfo memory = Ort::MemoryInfo::CreateCpu(OrtArenaAllocator, OrtMemTypeDefault);
    std::vector<float> input = std::vector<float>(3 * 518 * 518);
    Impl(const Path &assets) : camera(assets / L"fit.json") {
        Ort::SessionOptions options;
        cv::setNumThreads(4);
        options.SetIntraOpNumThreads(6);
        options.SetGraphOptimizationLevel(GraphOptimizationLevel::ORT_ENABLE_ALL);
        session = Ort::Session(env, (assets / L"depth-anything-v2-small.onnx").c_str(), options);
    }
    Mat1f infer(const Mat3b &left) {
        constexpr int N = 518, pixels = N * N;
        Mat3b small;
        resize(left, small, {N, N}, 0, 0, INTER_CUBIC);
        for (int i = 0; i < pixels; ++i) {
            auto bgr = small.ptr<Vec3b>()[i];
            input[i] = (bgr[2] / 255.f - .485f) / .229f;
            input[pixels + i] = (bgr[1] / 255.f - .456f) / .224f;
            input[pixels * 2 + i] = (bgr[0] / 255.f - .406f) / .225f;
        }
        int64_t shape[] = {1, 3, N, N};
        auto tensor = Ort::Value::CreateTensor<float>(memory, input.data(), input.size(), shape, 4);
        const char *inputs[] = {"pixel_values"};
        const char *outputs[] = {"predicted_depth"};
        auto result = session.Run(Ort::RunOptions{nullptr}, inputs, &tensor, 1, outputs, 1);
        if (result[0].GetTensorTypeAndShapeInfo().GetElementCount() != pixels)
            throw std::runtime_error("深度模型输出尺寸不匹配");
        Mat1f scaled;
        resize(Mat1f(N, N, result[0].GetTensorMutableData<float>()), scaled, {760, 760}, 0, 0,
               INTER_CUBIC);
        return scaled;
    }
};
Engine::Engine(const Path &assets) : impl(std::make_unique<Impl>(assets)) {}
Engine::~Engine() = default;
double Engine::distance(int x, int y, float z) const {
    const auto &g = impl->camera;
    double dx = (x - g.cx) / g.focal, dy = (y - g.cy) / g.focal;
    return z * std::sqrt(1 + dx * dx + dy * dy);
}

Mat3b palette() {
    const Vec3f stops[] = {{67, 152, 255}, {119, 221, 250}, {180, 215, 106},
                           {180, 156, 40}, {160, 93, 51},   {75, 32, 34}};
    Mat3b ramp(256, 1);
    for (int i = 0; i < 256; i++) {
        float p = i / 51.f;
        int j = std::min(4, int(p));
        ramp(i, 0) = stops[j] * (1 - (p - j)) + stops[j + 1] * (p - j);
    }
    return ramp;
}
static void colorize(Result &result) {
    std::vector<float> sample;
    for (int i = 0; i < result.z.rows; i += 4)
        for (int j = 0; j < result.z.cols; j += 4)
            sample.push_back(result.z(i, j));
    std::sort(sample.begin(), sample.end());
    result.low = std::floor(sample[sample.size() / 1000] * 10.) * .1;
    result.high = std::max(result.low + .5,
                           std::ceil(sample[sample.size() - 1 - sample.size() / 1000] * 10.) * .1);
    Mat1b index;
    double scale = 255. / (result.high - result.low);
    result.z.convertTo(index, CV_8U, scale, -scale * result.low);
    applyColorMap(index, result.color, palette());
}
Result Engine::run(const Mat3b &image) {
    if (image.size() != Size(3040, 1520))
        throw std::runtime_error("双目图尺寸应为 3040 × 1520");
    Result result;
    const auto start = Clock::now();
    Mat3b left = image.colRange(0, 1520), right = image.colRange(1520, 3040);
    auto prediction = std::async(std::launch::async, [&] {
        auto t = Clock::now();
        auto depth = impl->infer(left);
        result.ms.mono = elapsed(t);
        return depth;
    });
    auto t = Clock::now();
    auto matches = stereo(left, right, impl->camera);
    result.ms.stereo = elapsed(t);
    auto relative = prediction.get();
    t = Clock::now();
    fuse(relative, matches, result);
    result.ms.fusion = elapsed(t);
    result.ms.compute = elapsed(start);
    t = Clock::now();
    colorize(result);
    result.ms.color = elapsed(t);
    return result;
}
} // namespace click
