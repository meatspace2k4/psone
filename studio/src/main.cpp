// PSone Studio main: window, docking, menu, mod loading with hot reload.
// Mods: studio/mods/*.json, one view each ({"title","type",...}); see mods/_types.json. Edits apply within a second.
// Command line: psone-studio [--session <id|latest>] [--goto <hex addr>] [--screenshot <png path>]
#include "studio.hpp"

#define GL_SILENCE_DEPRECATION
#include <GLFW/glfw3.h>
#include <OpenGL/gl3.h>
#include <imgui_impl_glfw.h>
#include <imgui_impl_opengl3.h>
#include <imgui_internal.h>
#include <implot.h>

#include <cstdio>
#include <fstream>

using namespace psone;
namespace fs = std::filesystem;

struct Mod {
    fs::path file;
    fs::file_time_type stamp;
    std::unique_ptr<View> view;
    std::string error;
};

static void loadMods(Studio &st, std::vector<Mod> &mods) {
    fs::path dir = st.root / "mods";
    std::vector<fs::path> files;
    for (const auto &e : fs::directory_iterator(dir))
        if (e.path().extension() == ".json" && e.path().filename().string()[0] != '_') files.push_back(e.path());
    std::sort(files.begin(), files.end());
    // drop removed files
    mods.erase(std::remove_if(mods.begin(), mods.end(), [&](const Mod &m) { return std::find(files.begin(), files.end(), m.file) == files.end(); }), mods.end());
    for (const auto &p : files) {
        auto it = std::find_if(mods.begin(), mods.end(), [&](const Mod &m) { return m.file == p; });
        std::error_code ec;
        auto t = fs::last_write_time(p, ec);
        if (it != mods.end() && it->stamp == t) continue;
        if (it == mods.end()) { mods.push_back(Mod{p, {}, nullptr, ""}); it = mods.end() - 1; }
        it->stamp = t;
        std::ifstream f(p);
        auto j = nlohmann::json::parse(f, nullptr, false);
        if (!j.is_object()) { it->error = "does not parse as JSON; keeping the last good version"; continue; }
        std::string type = j.value("type", "");
        bool sameType = it->view && it->view->spec.value("type", "") == type;
        if (!sameType) {
            auto v = makeView(type);
            if (!v) { it->error = "unknown type '" + type + "' (see mods/_types.json)"; continue; }
            it->view = std::move(v);
        }
        it->view->spec = j;
        it->view->title = j.value("title", p.stem().string()) + "###" + p.stem().string();
        it->view->open = j.value("open", true);
        it->error.clear();
    }
}

static void defaultLayout(ImGuiID dock, std::vector<Mod> &mods) {
    ImGui::DockBuilderRemoveNode(dock);
    ImGui::DockBuilderAddNode(dock, ImGuiDockNodeFlags_DockSpace);
    ImGui::DockBuilderSetNodeSize(dock, ImGui::GetMainViewport()->Size);
    ImGuiID center = dock, left, right, bottom;
    left = ImGui::DockBuilderSplitNode(center, ImGuiDir_Left, 0.26f, nullptr, &center);
    right = ImGui::DockBuilderSplitNode(center, ImGuiDir_Right, 0.34f, nullptr, &center);
    bottom = ImGui::DockBuilderSplitNode(center, ImGuiDir_Down, 0.30f, nullptr, &center);
    for (auto &m : mods) {
        if (!m.view) continue;
        std::string d = m.view->spec.value("dock", "center");
        ImGuiID id = d == "left" ? left : d == "right" ? right : d == "bottom" ? bottom : center;
        ImGui::DockBuilderDockWindow(m.view->title.c_str(), id);
    }
    ImGui::DockBuilderFinish(dock);
}

static void saveScreenshot(GLFWwindow *w, const std::string &path) {
    int fw, fh;
    glfwGetFramebufferSize(w, &fw, &fh);
    std::vector<unsigned char> px(size_t(fw) * fh * 3);
    glPixelStorei(GL_PACK_ALIGNMENT, 1);
    glReadPixels(0, 0, fw, fh, GL_RGB, GL_UNSIGNED_BYTE, px.data());
    FILE *f = std::fopen(path.c_str(), "wb");
    if (!f) return;
    std::fprintf(f, "P6\n%d %d\n255\n", fw, fh);
    for (int y = fh - 1; y >= 0; y--) std::fwrite(px.data() + size_t(y) * fw * 3, 1, size_t(fw) * 3, f);
    std::fclose(f);
}

int main(int argc, char **argv) {
    Studio st;
    st.root = fs::path(PSONE_STUDIO_ROOT);
    std::string wantSession, screenshot;
    unsigned wantGoto = 0;
    for (int i = 1; i + 1 < argc; i += 2) {
        std::string a = argv[i];
        if (a == "--session") wantSession = argv[i + 1];
        else if (a == "--goto") wantGoto = parseHex(argv[i + 1]);
        else if (a == "--screenshot") screenshot = argv[i + 1];
    }

    if (!glfwInit()) return 1;
    glfwWindowHint(GLFW_CONTEXT_VERSION_MAJOR, 3);
    glfwWindowHint(GLFW_CONTEXT_VERSION_MINOR, 2);
    glfwWindowHint(GLFW_OPENGL_PROFILE, GLFW_OPENGL_CORE_PROFILE);
    glfwWindowHint(GLFW_OPENGL_FORWARD_COMPAT, GL_TRUE);
    GLFWwindow *win = glfwCreateWindow(1600, 1000, "PSone Studio", nullptr, nullptr);
    if (!win) return 1;
    glfwMakeContextCurrent(win);
    glfwSwapInterval(1);

    IMGUI_CHECKVERSION();
    ImGui::CreateContext();
    ImPlot::CreateContext();
    ImGuiIO &io = ImGui::GetIO();
    io.ConfigFlags |= ImGuiConfigFlags_DockingEnable;
    static std::string ini = (st.root / "studio.ini").string();
    io.IniFilename = ini.c_str();
    float scale = 1.0f;
    glfwGetWindowContentScale(win, &scale, nullptr);
    ImFontConfig fc;
    fc.SizePixels = 14.0f * scale;
    io.Fonts->AddFontDefault(&fc);
    io.FontGlobalScale = 1.0f / scale;
    std::string themeErr;
    loadImHexTheme(st.root / "themes" / "dark.json", themeErr);
    ImGui_ImplGlfw_InitForOpenGL(win, true);
    ImGui_ImplOpenGL3_Init("#version 150");

    std::vector<Mod> mods;
    st.sessions = listSessions();
    if (!wantSession.empty()) {
        for (const auto &s : st.sessions)
            if (s.id == wantSession || (wantSession == "latest" && s.live)) { st.attach(s); break; }
    }
    st.gotoRequest = wantGoto;
    bool needLayout = !fs::exists(ini);
    auto lastScan = std::chrono::steady_clock::now() - std::chrono::seconds(5);
    int frames = 0;

    while (!glfwWindowShouldClose(win)) {
        glfwPollEvents();
        auto now = std::chrono::steady_clock::now();
        if (now - lastScan > std::chrono::seconds(1)) {
            lastScan = now;
            loadMods(st, mods);
            st.sessions = listSessions();
            // follow runs: when the attached session has ended and a newer one is live, switch to it
            const Session *cur = st.selected();
            if ((!cur || !cur->live) && !st.sessions.empty() && st.sessions.front().live && st.sessions.front().id != st.session)
                st.attach(st.sessions.front());
        }
        st.refresh();

        ImGui_ImplOpenGL3_NewFrame();
        ImGui_ImplGlfw_NewFrame();
        ImGui::NewFrame();

        bool resetLayout = false;
        if (ImGui::BeginMainMenuBar()) {
            if (ImGui::BeginMenu("Session")) {
                for (const auto &s : st.sessions) {
                    std::string l = (s.live ? "* " : "  ") + s.id;
                    if (ImGui::MenuItem(l.c_str(), nullptr, s.id == st.session)) st.attach(s);
                }
                ImGui::EndMenu();
            }
            if (ImGui::BeginMenu("Debug")) {
                ImGui::MenuItem("Live debugger polling (slows the emulator)", nullptr, &st.debugPolling);
                ImGui::EndMenu();
            }
            if (ImGui::BeginMenu("View")) {
                for (auto &m : mods) if (m.view) ImGui::MenuItem(m.view->spec.value("title", "?").c_str(), nullptr, &m.view->open);
                ImGui::Separator();
                if (ImGui::MenuItem("Reset layout")) resetLayout = true;
                ImGui::EndMenu();
            }
            ImGui::TextDisabled("  %s  |  %s", st.session.empty() ? "no session" : st.session.c_str(), st.machine.status.c_str());
            ImGui::EndMainMenuBar();
        }

        ImGuiID dock = ImGui::DockSpaceOverViewport(0, ImGui::GetMainViewport());
        // a mod added since the layout was saved has no window settings: rebuild the layout once to dock it
        if (frames == 2 && !needLayout)
            for (auto &m : mods)
                if (m.view && !ImGui::FindWindowSettingsByID(ImHashStr(m.view->title.c_str()))) { needLayout = true; break; }
        if ((needLayout && frames == 2) || resetLayout) { defaultLayout(dock, mods); needLayout = false; }

        for (auto &m : mods) {
            if (!m.view) {
                ImGui::Begin(m.file.stem().string().c_str());
                ImGui::TextColored(ImVec4(1, 0.5f, 0.3f, 1), "%s: %s", m.file.filename().string().c_str(), m.error.c_str());
                ImGui::End();
                continue;
            }
            if (!m.view->open) continue;
            if (ImGui::Begin(m.view->title.c_str(), &m.view->open)) {
                if (!m.error.empty()) ImGui::TextColored(ImVec4(1, 0.5f, 0.3f, 1), "%s", m.error.c_str());
                m.view->draw(st);
            }
            ImGui::End();
        }

        ImGui::Render();
        int fw, fh;
        glfwGetFramebufferSize(win, &fw, &fh);
        glViewport(0, 0, fw, fh);
        glClearColor(0.08f, 0.08f, 0.09f, 1);
        glClear(GL_COLOR_BUFFER_BIT);
        ImGui_ImplOpenGL3_RenderDrawData(ImGui::GetDrawData());
        if (!screenshot.empty() && frames == 90) { saveScreenshot(win, screenshot); screenshot.clear(); }
        glfwSwapBuffers(win);
        frames++;
    }

    ImGui_ImplOpenGL3_Shutdown();
    ImGui_ImplGlfw_Shutdown();
    ImPlot::DestroyContext();
    ImGui::DestroyContext();
    glfwTerminate();
}
