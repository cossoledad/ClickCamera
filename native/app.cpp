#include "depth.hpp"
#include <windows.h>
#include <windowsx.h>
#include <commdlg.h>
#include <shellapi.h>
#include <opencv2/imgcodecs.hpp>
#include <algorithm>
#include <format>
#include <future>
#include <fstream>
#include <utility>

using namespace click;
namespace {
constexpr UINT done = WM_APP + 1, openId = 100, repeatId = 101;
constexpr COLORREF ink = RGB(26, 36, 52), muted = RGB(84, 101, 120), accent = RGB(0, 104, 103);
struct Frame {
    Path path;
    cv::Mat3b left;
    Result result;
    double decode{}, draw{}, total{};
    Clock::time_point started;
};
std::wstring wide(const char *error) {
    int n = MultiByteToWideChar(CP_UTF8, 0, error, -1, nullptr, 0);
    if (n <= 0)
        return L"处理失败";
    std::wstring text(n, 0);
    MultiByteToWideChar(CP_UTF8, 0, error, -1, text.data(), n);
    text.resize(n - 1);
    return text;
}
void fill(HDC dc, RECT r, COLORREF c) {
    SetDCBrushColor(dc, c);
    FillRect(dc, &r, GetStockBrush(DC_BRUSH));
}
void label(HDC dc, RECT r, const std::wstring &text, HFONT font, COLORREF color, UINT align = DT_LEFT) {
    auto old = SelectObject(dc, font);
    SetTextColor(dc, color);
    SetBkMode(dc, TRANSPARENT);
    DrawTextW(dc, text.c_str(), -1, &r,
              DT_NOPREFIX | DT_SINGLELINE | DT_VCENTER | DT_END_ELLIPSIS | align);
    SelectObject(dc, old);
}
void drawImage(HDC dc, RECT r, const cv::Mat3b &image) {
    BITMAPINFO info{};
    info.bmiHeader = {sizeof(BITMAPINFOHEADER), image.cols, -image.rows, 1, 24, BI_RGB};
    SetStretchBltMode(dc, HALFTONE);
    SetBrushOrgEx(dc, 0, 0, nullptr);
    StretchDIBits(dc, r.left, r.top, r.right - r.left, r.bottom - r.top, 0, 0, image.cols, image.rows,
                  image.data, &info, DIB_RGB_COLORS, SRCCOPY);
}
struct App {
    HWND window{}, open{}, repeat{};
    HFONT normal{}, bold{};
    UINT dpi = 96;
    std::unique_ptr<Engine> engine;
    std::future<Frame> job;
    Frame frame;
    Path pending, smokeOutput;
    double load{};
    bool loading = true, firstPaint = false;
    RECT panes[2]{};
    std::wstring probe, error;

    ~App() {
        if (job.valid())
            job.wait();
        DeleteObject(normal);
        DeleteObject(bold);
    }
    int px(int n) const { return MulDiv(n, dpi, 96); }
    void fonts() {
        dpi = GetDpiForWindow(window);
        DeleteObject(normal);
        DeleteObject(bold);
        auto font = [&](int weight) {
            return CreateFontW(-px(15), 0, 0, 0, weight, FALSE, FALSE, FALSE, DEFAULT_CHARSET,
                               OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, CLEARTYPE_QUALITY, DEFAULT_PITCH,
                               L"Microsoft YaHei UI");
        };
        normal = font(FW_NORMAL);
        bold = font(FW_BOLD);
    }
    HWND button(UINT id, const wchar_t *text) {
        return CreateWindowW(L"BUTTON", text, WS_CHILD | WS_TABSTOP | BS_OWNERDRAW, 0, 0, 0, 0, window,
                             reinterpret_cast<HMENU>(UINT_PTR(id)), GetModuleHandle(nullptr), nullptr);
    }
    void drawButton(const DRAWITEMSTRUCT &b) {
        bool primary = b.CtlID == openId, pressed = b.itemState & ODS_SELECTED;
        fill(b.hDC, b.rcItem,
             primary ? (pressed ? RGB(0, 78, 78) : accent)
                     : (pressed ? RGB(212, 224, 230) : RGB(230, 237, 242)));
        label(b.hDC, b.rcItem, primary ? L"选择双目图" : L"重新计算", bold,
              primary ? RGB(255, 255, 255) : ink, DT_CENTER);
        if (b.itemState & ODS_FOCUS)
            DrawFocusRect(b.hDC, &b.rcItem);
    }
    void layout() {
        if (!open)
            return;
        RECT r;
        GetClientRect(window, &r);
        int w = r.right, h = r.bottom;
        bool empty = frame.left.empty();
        int side = std::max(1, std::min((w - px(52)) / 2, h - px(148)));
        int x = (w - 2 * side - px(12)) / 2, y = px(96) + (h - side - px(148)) / 2;
        panes[0] = {x, y, x + side, y + side};
        panes[1] = {x + side + px(12), y, x + 2 * side + px(12), y + side};
        MoveWindow(open, empty ? (w - px(146)) / 2 : px(20), empty ? h / 2 - px(30) : px(14),
                   px(empty ? 146 : 116), px(36), TRUE);
        MoveWindow(repeat, px(146), px(14), px(104), px(36), TRUE);
        ShowWindow(open, (!job.valid() || loading) && pending.empty() ? SW_SHOWNA : SW_HIDE);
        ShowWindow(repeat, !empty && !job.valid() ? SW_SHOWNA : SW_HIDE);
        InvalidateRect(window, nullptr, FALSE);
    }
    void init() {
        fonts();
        open = button(openId, L"选择双目图");
        repeat = button(repeatId, L"重新计算");
        DragAcceptFiles(window, TRUE);
        job = std::async(std::launch::async, [this] {
            auto t = Clock::now();
            try {
                engine = std::make_unique<Engine>(executableDir());
                load = elapsed(t);
            } catch (...) {
                PostMessageW(window, done, 0, 0);
                throw;
            }
            PostMessageW(window, done, 0, 0);
            return Frame{};
        });
        layout();
    }
    void start(Path path) {
        if (path.empty())
            return;
        if (loading) {
            pending = path;
            layout();
            return;
        }
        if (job.valid() || !engine)
            return;
        error.clear();
        probe.clear();
        job = std::async(std::launch::async, [this, path] {
            Frame next;
            try {
                next.started = Clock::now();
                next.path = path;
                auto pair = readPair(path);
                next.decode = elapsed(next.started);
                next.result = engine->run(pair);
                next.left = pair.colRange(0, 1520).clone();
            } catch (...) {
                PostMessageW(window, done, 0, 0);
                throw;
            }
            PostMessageW(window, done, 0, 0);
            return next;
        });
        layout();
    }
    void complete() {
        try {
            auto next = job.get();
            if (loading) {
                loading = false;
                auto path = std::exchange(pending, {});
                if (!path.empty())
                    start(path);
            } else {
                frame = std::move(next);
                probe.clear();
                firstPaint = true;
            }
            layout();
            if (!smokeOutput.empty() && firstPaint)
                smoke();
        } catch (const std::exception &e) {
            error = wide(e.what());
            if (!smokeOutput.empty()) {
                PostQuitMessage(1);
                return;
            }
            if (loading) {
                MessageBoxW(window, error.c_str(), L"模型加载失败", MB_ICONERROR);
                DestroyWindow(window);
            } else
                layout();
        }
    }
    void choose() {
        if (job.valid() && !loading)
            return;
        std::wstring name(32768, 0);
        OPENFILENAMEW f{sizeof(f)};
        f.hwndOwner = window;
        f.lpstrFile = name.data();
        f.nMaxFile = DWORD(name.size());
        f.lpstrFilter = L"左右并排双目图 (*.jpg;*.jpeg;*.png)\0*.jpg;*.jpeg;*.png\0\0";
        f.Flags = OFN_FILEMUSTEXIST | OFN_NOCHANGEDIR | OFN_EXPLORER;
        if (GetOpenFileNameW(&f))
            start(name.c_str());
    }
    void hover(POINT pt) {
        if (frame.left.empty() || job.valid())
            return;
        std::wstring next;
        for (auto r : panes)
            if (PtInRect(&r, pt)) {
                auto coord = [](int v, int d) { return std::clamp(int((v + .5) * 1520 / d), 0, 1519); };
                int x = coord(pt.x - r.left, r.right - r.left),
                    y = coord(pt.y - r.top, r.bottom - r.top);
                float z = frame.result.z(y, x);
                next = std::format(L"Z  {:.2f} m      到左光心  {:.2f} m", z, engine->distance(x, y, z));
            }
        if (probe == next)
            return;
        probe = next;
        TRACKMOUSEEVENT ev{sizeof(ev), TME_LEAVE, window, 0};
        TrackMouseEvent(&ev);
        RECT bar;
        GetClientRect(window, &bar);
        bar.left = bar.right - px(325);
        bar.bottom = px(60);
        InvalidateRect(window, &bar, FALSE);
    }
    void render(HDC dc, RECT rc, bool full, bool footerOnly = false) {
        int w = rc.right, h = rc.bottom;
        fill(dc, rc, RGB(247, 249, 251));
        if (!footerOnly) {
            if (frame.left.empty()) {
                auto hint =
                    pending.empty() ? L"或拖入 3040 × 1520 的左右并排 JPG / PNG" : L"正在计算深度…";
                label(dc, {0, h / 2 + px(15), w, h / 2 + px(50)}, hint, normal, muted, DT_CENTER);
            } else {
                bool busy = job.valid();
                label(dc, {busy ? px(20) : px(266), 0, w - px(325), px(64)},
                      busy ? L"正在计算深度…" : frame.path.filename().wstring(), normal, ink);
                if (!busy)
                    label(dc, {w - px(325), 0, w - px(20), px(64)},
                          probe.empty() ? L"移至图上查看距离" : probe, bold, accent, DT_RIGHT);
                if (full) {
                    auto a = panes[0], b = panes[1];
                    RECT l{a.left, a.top - px(36), a.right, a.top},
                        r{b.left, b.top - px(36), b.right, b.top};
                    label(dc, l, L"左镜头", bold, ink);
                    label(dc, r, L"光轴深度 Z", bold, ink);
                    label(dc, r, std::format(L"{:.1f} m  远", frame.result.high), normal, muted,
                          DT_RIGHT);
                    r.right -= px(75);
                    auto ramp = palette();
                    int length = px(100);
                    for (int i = 0; i < length; i++) {
                        auto c = ramp(i * 255 / (length - 1), 0);
                        int x = r.right - length + i;
                        fill(dc, {x, r.top + px(14), x + 1, r.bottom - px(14)}, RGB(c[2], c[1], c[0]));
                    }
                    r.right -= length + px(10);
                    label(dc, r, std::format(L"近  {:.1f} m", frame.result.low), normal, muted,
                          DT_RIGHT);
                    drawImage(dc, a, frame.left);
                    drawImage(dc, b, frame.result.color);
                }
            }
        }
        if (!full)
            return;
        auto status =
            loading ? std::wstring(L"正在加载模型…") : std::format(L"模型加载  {:.0f} ms", load);
        if (!frame.left.empty()) {
            auto m = frame.result.ms;
            status = std::format(L"深度 {:.0f} ms    双目 {:.0f}  /  模型 {:.0f}（并行）    融合 {:.0f} "
                                 L"   读图 {:.0f}    着色 {:.0f}    绘制 {:.0f}    总计 {:.0f} ms",
                                 m.compute, m.stereo, m.mono, m.fusion, frame.decode, m.color,
                                 frame.draw, frame.total);
        }
        label(dc, {px(20), h - px(42), w - px(20), h - px(4)}, error.empty() ? status : error, normal,
              error.empty() ? muted : RGB(170, 48, 29), DT_CENTER);
    }
    void paint() {
        PAINTSTRUCT ps;
        HDC dest = BeginPaint(window, &ps);
        RECT r;
        GetClientRect(window, &r);
        bool full = firstPaint || ps.rcPaint.bottom > px(64);
        auto startTime = Clock::now();
        auto dc = CreateCompatibleDC(dest);
        auto bmp = CreateCompatibleBitmap(dest, r.right, full ? r.bottom : px(64));
        auto prev = SelectObject(dc, bmp);
        render(dc, r, full, !firstPaint && ps.rcPaint.top >= r.bottom - px(44));
        BitBlt(dest, 0, 0, r.right, full ? r.bottom : px(64), dc, 0, 0, SRCCOPY);
        SelectObject(dc, prev);
        DeleteObject(bmp);
        DeleteDC(dc);
        EndPaint(window, &ps);
        if (firstPaint && !IsIconic(window)) {
            GdiFlush();
            firstPaint = false;
            frame.draw = elapsed(startTime);
            frame.total = elapsed(frame.started);
            RECT footer{0, r.bottom - px(44), r.right, r.bottom};
            InvalidateRect(window, &footer, FALSE);
        }
    }
    // Exercise the real message loop and rendering code without opening a visible window.
    void smoke() {
        RECT r;
        GetClientRect(window, &r);
        BITMAPINFO info{};
        info.bmiHeader = {sizeof(BITMAPINFOHEADER), r.right, -r.bottom, 1, 32, BI_RGB};
        void *pixels = nullptr;
        auto dc = CreateCompatibleDC(nullptr);
        auto bmp = CreateDIBSection(dc, &info, DIB_RGB_COLORS, &pixels, nullptr, 0);
        if (!bmp) {
            DeleteDC(dc);
            PostQuitMessage(1);
            return;
        }
        auto prev = SelectObject(dc, bmp);
        auto t = Clock::now();
        render(dc, r, true);
        GdiFlush();
        frame.draw = elapsed(t);
        frame.total = elapsed(frame.started);
        render(dc, r, true);
        for (auto btn : {open, repeat}) {
            RECT rect;
            GetWindowRect(btn, &rect);
            MapWindowPoints(nullptr, window, reinterpret_cast<POINT *>(&rect), 2);
            DRAWITEMSTRUCT b{};
            b.CtlID = GetDlgCtrlID(btn);
            b.rcItem = rect;
            b.hDC = dc;
            drawButton(b);
        }
        GdiFlush();
        cv::Mat4b copy = cv::Mat4b(r.bottom, r.right, static_cast<cv::Vec4b *>(pixels)).clone();
        SelectObject(dc, prev);
        DeleteObject(bmp);
        DeleteDC(dc);
        for (auto &p : copy)
            p[3] = 255;
        std::vector<uchar> png;
        std::ofstream file(smokeOutput, std::ios::binary);
        bool ok = cv::imencode(".png", copy, png) &&
                  file.write(reinterpret_cast<char *>(png.data()), png.size());
        PostQuitMessage(ok ? 0 : 1);
    }
};
LRESULT CALLBACK proc(HWND w, UINT msg, WPARAM wp, LPARAM lp) {
    auto p = reinterpret_cast<App *>(GetWindowLongPtrW(w, GWLP_USERDATA));
    if (msg == WM_CREATE) {
        p = static_cast<App *>(reinterpret_cast<CREATESTRUCTW *>(lp)->lpCreateParams);
        SetWindowLongPtrW(w, GWLP_USERDATA, LONG_PTR(p));
        p->window = w;
        p->init();
        return 0;
    }
    if (!p)
        return DefWindowProcW(w, msg, wp, lp);
    switch (msg) {
    case WM_COMMAND:
        if (LOWORD(wp) == openId)
            p->choose();
        if (LOWORD(wp) == repeatId)
            p->start(p->frame.path);
        return 0;
    case WM_DROPFILES: {
        auto drop = reinterpret_cast<HDROP>(wp);
        std::wstring name(DragQueryFileW(drop, 0, nullptr, 0) + 1, 0);
        DragQueryFileW(drop, 0, name.data(), UINT(name.size()));
        DragFinish(drop);
        p->start(name.c_str());
        return 0;
    }
    case done:
        p->complete();
        return 0;
    case WM_DRAWITEM:
        p->drawButton(*reinterpret_cast<DRAWITEMSTRUCT *>(lp));
        return TRUE;
    case WM_MOUSEMOVE:
        p->hover({GET_X_LPARAM(lp), GET_Y_LPARAM(lp)});
        return 0;
    case WM_MOUSELEAVE:
        p->hover({-1, -1});
        return 0;
    case WM_SIZE:
        p->layout();
        return 0;
    case WM_GETMINMAXINFO:
        reinterpret_cast<MINMAXINFO *>(lp)->ptMinTrackSize = {p->px(800), p->px(480)};
        return 0;
    case WM_DPICHANGED: {
        auto r = reinterpret_cast<RECT *>(lp);
        p->fonts();
        SetWindowPos(w, nullptr, r->left, r->top, r->right - r->left, r->bottom - r->top,
                     SWP_NOZORDER | SWP_NOACTIVATE);
        p->layout();
        return 0;
    }
    case WM_PAINT:
        p->paint();
        return 0;
    case WM_ERASEBKGND:
        return 1;
    case WM_DESTROY:
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(w, msg, wp, lp);
}
} // namespace
int WINAPI wWinMain(HINSTANCE instance, HINSTANCE, PWSTR, int show) {
    SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    App app;
    int count = 0;
    auto args = CommandLineToArgvW(GetCommandLineW(), &count);
    if (count == 4 && std::wstring_view(args[1]) == L"--smoke") {
        app.pending = args[2];
        app.smokeOutput = args[3];
    } else if (count == 2)
        app.pending = args[1];
    LocalFree(args);
    WNDCLASSW wc{};
    wc.hInstance = instance;
    wc.lpfnWndProc = proc;
    wc.lpszClassName = L"ClickCamera.Depth";
    wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    wc.hIcon = LoadIconW(nullptr, IDI_APPLICATION);
    if (!RegisterClassW(&wc))
        return 1;
    app.dpi = GetDpiForSystem();
    RECT work;
    SystemParametersInfoW(SPI_GETWORKAREA, 0, &work, 0);
    int width = std::min(app.px(1120), int(work.right - work.left));
    int height = std::min(app.px(710), int(work.bottom - work.top));
    auto w = CreateWindowW(wc.lpszClassName, L"ClickCamera   ·   双目深度",
                           WS_OVERLAPPEDWINDOW | WS_CLIPCHILDREN, (work.left + work.right - width) / 2,
                           (work.top + work.bottom - height) / 2, width, height, nullptr, nullptr,
                           instance, &app);
    if (!w)
        return 1;
    if (app.smokeOutput.empty())
        ShowWindow(w, show);
    MSG m;
    while (GetMessageW(&m, nullptr, 0, 0) > 0) {
        if (m.message == WM_KEYDOWN && m.wParam == VK_F5) {
            app.start(app.frame.path);
            continue;
        }
        if (m.message == WM_KEYDOWN && m.wParam == 'O' && GetKeyState(VK_CONTROL) < 0) {
            app.choose();
            continue;
        }
        if (!IsDialogMessageW(w, &m)) {
            TranslateMessage(&m);
            DispatchMessageW(&m);
        }
    }
    return int(m.wParam);
}
