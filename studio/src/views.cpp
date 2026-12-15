// View renderers. A mod's "type" picks one; every other key in the mod is its configuration.
// mods/_types.json documents each type and its keys. Adding a type = a class here + a line in makeView().
#include "studio.hpp"

#define GL_SILENCE_DEPRECATION
#include <OpenGL/gl3.h>
#include <capstone/capstone.h>
#include <implot.h>

#include <algorithm>
#include <cmath>
#include <cstring>
#include <fstream>

namespace psone {

    namespace fs = std::filesystem;

    static ImVec4 colorOf(const nlohmann::json &spec, const char *key, ImVec4 def) {
        if (!spec.contains(key) || !spec[key].is_string()) return def;
        std::string s = spec[key];
        if (s.size() == 7 && s[0] == '#') s += "FF";
        if (s.size() != 9 || s[0] != '#') return def;
        unsigned v = unsigned(std::stoul(s.substr(1), nullptr, 16));
        return ImVec4(float(v >> 24) / 255.f, float((v >> 16) & 0xff) / 255.f, float((v >> 8) & 0xff) / 255.f, float(v & 0xff) / 255.f);
    }

    static void needAttach(Studio &s) {
        ImGui::TextDisabled("%s", s.machine.status.c_str());
    }

    // ---- sessions -------------------------------------------------------------------------------------
    struct SessionsView : View {
        void draw(Studio &s) override {
            if (ImGui::Button("Refresh")) s.sessions = listSessions();
            ImGui::SameLine();
            ImGui::TextDisabled("%s", (observatoryRoot() / "bus").string().c_str());
            if (ImGui::BeginTable("sess", 4, ImGuiTableFlags_RowBg | ImGuiTableFlags_ScrollY | ImGuiTableFlags_Resizable)) {
                ImGui::TableSetupColumn("", ImGuiTableColumnFlags_WidthFixed, 32);
                ImGui::TableSetupColumn("Session");
                ImGui::TableSetupColumn("Title");
                ImGui::TableSetupColumn("Debug", ImGuiTableColumnFlags_WidthFixed, 60);
                ImGui::TableHeadersRow();
                for (const auto &se : s.sessions) {
                    ImGui::TableNextRow();
                    ImGui::TableNextColumn();
                    ImGui::TextColored(se.live ? ImVec4(0.3f, 0.9f, 0.4f, 1) : ImVec4(0.5f, 0.5f, 0.5f, 1), se.live ? "live" : "");
                    ImGui::TableNextColumn();
                    if (ImGui::Selectable(se.id.c_str(), se.id == s.session, ImGuiSelectableFlags_SpanAllColumns)) s.attach(se);
                    ImGui::TableNextColumn();
                    ImGui::TextUnformatted(se.meta.is_object() ? se.meta.value("title", "").c_str() : "");
                    ImGui::TableNextColumn();
                    if (se.debugPort) ImGui::Text("%d", se.debugPort);
                }
                ImGui::EndTable();
            }
        }
    };

    // ---- debugger controls and breakpoints ------------------------------------------------------------
    struct ControlsView : View {
        char bp[16] = "";
        void draw(Studio &s) override {
            needAttach(s);
            if (!link().connected()) return;
            auto &m = s.machine;
            if (m.stopped ? ImGui::Button("Continue") : ImGui::Button("Pause")) { link().request(m.stopped ? "continue" : "pause"); s.lastRefresh = {}; }
            for (int n : spec.value("step_insns", std::vector<int>{1, 10, 100})) {
                ImGui::SameLine();
                std::string l = "Step " + std::to_string(n);
                if (ImGui::Button(l.c_str())) { link().request("step", {{"insns", n}}); s.lastRefresh = {}; }
            }
            for (int n : spec.value("step_fields", std::vector<int>{1, 60})) {
                ImGui::SameLine();
                std::string l = n == 1 ? "Step field" : "Step " + std::to_string(n) + " fields";
                if (ImGui::Button(l.c_str())) { link().request("step_fields", {{"fields", n}}); s.lastRefresh = {}; }
            }
            ImGui::Separator();
            ImGui::SetNextItemWidth(110);
            bool enter = ImGui::InputTextWithHint("##bp", "PC (hex)", bp, sizeof bp, ImGuiInputTextFlags_CharsHexadecimal | ImGuiInputTextFlags_EnterReturnsTrue);
            ImGui::SameLine();
            if ((ImGui::Button("Add breakpoint") || enter) && bp[0]) { link().request("break_add", {{"pc", std::string(bp)}}); bp[0] = 0; s.lastRefresh = {}; }
            for (const auto &b : m.breakpoints) {
                std::string a = b.get<std::string>();
                ImGui::PushID(a.c_str());
                if (ImGui::SmallButton("x")) { link().request("break_del", {{"pc", a}}); s.lastRefresh = {}; }
                ImGui::SameLine();
                if (ImGui::Selectable(a.c_str())) s.gotoRequest = parseHex(a);
                ImGui::PopID();
            }
        }
    };

    // ---- registers ------------------------------------------------------------------------------------
    struct RegistersView : View {
        nlohmann::json prev;
        void draw(Studio &s) override {
            needAttach(s);
            const auto &r = s.machine.regs;
            if (!r.is_object() || !r.contains("gpr")) return;
            ImGui::Text("PC %s   field %d", r.value("pc", "").c_str(), r.value("field", 0));
            int cols = spec.value("columns", 2);
            if (ImGui::BeginTable("gpr", cols * 2, ImGuiTableFlags_RowBg | ImGuiTableFlags_SizingFixedFit)) {
                int i = 0;
                for (const auto &[name, v] : r["gpr"].items()) {
                    if (i++ % cols == 0) ImGui::TableNextRow();
                    ImGui::TableNextColumn();
                    ImGui::TextDisabled("%s", name.c_str());
                    ImGui::TableNextColumn();
                    bool changed = prev.contains(name) && prev[name] != v;
                    std::string val = v.get<std::string>();
                    if (changed) ImGui::TextColored(ImVec4(1, 0.8f, 0.3f, 1), "%s", val.c_str());
                    else ImGui::TextUnformatted(val.c_str());
                    if (ImGui::IsItemClicked()) s.gotoRequest = parseHex(val);
                }
                ImGui::EndTable();
            }
            ImGui::Text("hi %s  lo %s", r.value("hi", "").c_str(), r.value("lo", "").c_str());
            if (r.contains("cop0")) {
                const auto &c = r["cop0"];
                ImGui::Text("SR %s  CAUSE %s  EPC %s  BadVAddr %s", c.value("sr", "").c_str(), c.value("cause", "").c_str(),
                            c.value("epc", "").c_str(), c.value("badvaddr", "").c_str());
            }
            if (s.machine.stopped) prev = r["gpr"];
        }
    };

    // ---- disassembly ----------------------------------------------------------------------------------
    struct DisasmView : View {
        csh cs = 0;
        DisasmView() { cs_open(CS_ARCH_MIPS, cs_mode(CS_MODE_MIPS32 | CS_MODE_LITTLE_ENDIAN), &cs); }
        ~DisasmView() override { if (cs) cs_close(&cs); }
        bool follow = true;
        u32 base = 0x80030000;
        void draw(Studio &s) override {
            needAttach(s);
            if (!link().connected()) return;
            ImGui::Checkbox("Follow PC", &follow);
            ImGui::SameLine();
            ImGui::TextDisabled("click a line: toggle breakpoint; right-click: show in hex");
            int before = spec.value("lines_before", 16), total = spec.value("lines", 64);
            if (follow) base = s.machine.pc - u32(before) * 4;
            auto bytes = s.machine.read(base, size_t(total) * 4);
            std::vector<std::string> bps;
            for (const auto &b : s.machine.breakpoints) bps.push_back(b.get<std::string>());
            ImGui::BeginChild("dis");
            for (size_t o = 0; o + 4 <= bytes.size(); o += 4) {
                u32 a = base + u32(o);
                cs_insn *ins = nullptr;
                size_t n = cs_disasm(cs, bytes.data() + o, 4, a, 1, &ins);
                char word[16];
                std::snprintf(word, sizeof word, "%02x%02x%02x%02x", bytes[o + 3], bytes[o + 2], bytes[o + 1], bytes[o]);
                std::string as = hex32(a);
                std::transform(as.begin(), as.end(), as.begin(), ::tolower);
                bool bp = std::find(bps.begin(), bps.end(), as) != bps.end(), here = a == s.machine.pc;
                char line[160];
                std::snprintf(line, sizeof line, "%s %08X  %s  %-7s %s", bp ? "B" : " ", a, word,
                              n ? ins->mnemonic : ".word", n ? ins->op_str : "");
                if (n) cs_free(ins, n);
                if (here) ImGui::PushStyleColor(ImGuiCol_Text, ImVec4(1, 0.85f, 0.3f, 1));
                else if (bp) ImGui::PushStyleColor(ImGuiCol_Text, ImVec4(1, 0.45f, 0.45f, 1));
                if (ImGui::Selectable(line, here)) {
                    link().request(bp ? "break_del" : "break_add", {{"pc", as}});
                    s.lastRefresh = {};
                }
                if (ImGui::IsItemClicked(ImGuiMouseButton_Right)) s.gotoRequest = a;
                if (here || bp) ImGui::PopStyleColor();
            }
            ImGui::EndChild();
        }
    };

    // ---- hex editor (port of ImHex's hex view: 16 bytes per row, ASCII column, selection, editing) -----
    struct HexView : View {
        int region = 0;
        u32 editAddr = 0;
        bool editing = false;
        char editBuf[4] = "";
        char gotoBuf[16] = "";
        struct Region { const char *name; u32 base, size; };
        static constexpr Region regions[3] = {{"Main RAM", 0x80000000, 0x200000}, {"BIOS ROM", 0xBFC00000, 0x80000}, {"Scratchpad", 0x1F800000, 0x400}};

        ImU32 highlight(u32 a) const {
            for (const auto &h : spec.value("highlights", nlohmann::json::array())) {
                u32 ha = parseHex(h.value("addr", "0"));
                if (a >= ha && a < ha + h.value("len", 1)) {
                    ImVec4 c = colorOf(h, "color", ImVec4(0.3f, 0.6f, 1.0f, 0.35f));
                    return ImGui::ColorConvertFloat4ToU32(c);
                }
            }
            return 0;
        }

        void draw(Studio &s) override {
            needAttach(s);
            if (!link().connected()) return;
            ImGui::SetNextItemWidth(130);
            if (ImGui::BeginCombo("##region", regions[region].name)) {
                for (int i = 0; i < 3; i++) if (ImGui::Selectable(regions[i].name, i == region)) region = i;
                ImGui::EndCombo();
            }
            ImGui::SameLine();
            ImGui::SetNextItemWidth(110);
            if (ImGui::InputTextWithHint("##goto", "Go to (hex)", gotoBuf, sizeof gotoBuf,
                                         ImGuiInputTextFlags_CharsHexadecimal | ImGuiInputTextFlags_EnterReturnsTrue))
                s.gotoRequest = parseHex(gotoBuf);
            ImGui::SameLine();
            ImGui::TextDisabled("cursor %08X  selection %08X-%08X (%u bytes)", s.cursor, s.selectionStart, s.selectionEnd,
                                s.selectionEnd - s.selectionStart + 1);
            const Region &R = regions[region];
            u32 rows = R.size / 16;
            float rowH = ImGui::GetTextLineHeightWithSpacing();
            ImGui::BeginChild("hex", ImVec2(0, 0), ImGuiChildFlags_None, ImGuiWindowFlags_HorizontalScrollbar);
            if (s.gotoRequest) {
                for (int i = 0; i < 3; i++)
                    if (s.gotoRequest >= regions[i].base && s.gotoRequest < regions[i].base + regions[i].size) region = i;
                const Region &G = regions[region];
                if (s.gotoRequest >= G.base && s.gotoRequest < G.base + G.size) {
                    ImGui::SetScrollY(float((s.gotoRequest - G.base) / 16) * rowH - ImGui::GetWindowHeight() / 3);
                    s.cursor = s.selectionStart = s.selectionEnd = s.gotoRequest;
                }
                s.gotoRequest = 0;
            }
            ImGuiListClipper clip;
            clip.Begin(int(rows), rowH);
            auto *dl = ImGui::GetWindowDrawList();
            float cw = ImGui::CalcTextSize("0").x;
            while (clip.Step()) {
                u32 first = R.base + u32(clip.DisplayStart) * 16;
                auto data = s.machine.read(first, size_t(clip.DisplayEnd - clip.DisplayStart) * 16);
                for (int row = clip.DisplayStart; row < clip.DisplayEnd; row++) {
                    u32 ra = R.base + u32(row) * 16;
                    ImGui::TextDisabled("%08X", ra);
                    for (int c = 0; c < 16; c++) {
                        u32 a = ra + u32(c);
                        size_t idx = size_t(a - first);
                        u8 b = idx < data.size() ? data[idx] : 0;
                        ImGui::SameLine(cw * (10 + c * 3 + (c >= 8 ? 1 : 0)));
                        ImVec2 p = ImGui::GetCursorScreenPos();
                        ImVec2 q(p.x + cw * 2, p.y + ImGui::GetTextLineHeight());
                        bool sel = a >= s.selectionStart && a <= s.selectionEnd;
                        if (ImU32 hc = highlight(a)) dl->AddRectFilled(p, q, hc);
                        if (sel) dl->AddRectFilled(p, q, ImGui::GetColorU32(ImGuiCol_TextSelectedBg));
                        if (a == s.machine.pc || (a & ~3u) == (s.machine.pc & ~3u)) dl->AddRect(p, q, IM_COL32(255, 210, 80, 200));
                        if (editing && a == editAddr) {
                            ImGui::SetNextItemWidth(cw * 2.5f);
                            ImGui::SetKeyboardFocusHere();
                            if (ImGui::InputText("##e", editBuf, 3, ImGuiInputTextFlags_CharsHexadecimal | ImGuiInputTextFlags_EnterReturnsTrue)) {
                                link().request("poke", {{"addr", hex32(a)}, {"value", std::string(editBuf)}, {"size", 1}});
                                editing = false;
                                s.machine.invalidate();
                            }
                            if (ImGui::IsKeyPressed(ImGuiKey_Escape)) editing = false;
                            continue;
                        }
                        if (b == 0) ImGui::TextDisabled("%02X", b);
                        else ImGui::Text("%02X", b);
                        if (ImGui::IsItemHovered() && ImGui::IsMouseClicked(ImGuiMouseButton_Left)) {
                            s.cursor = a;
                            if (ImGui::GetIO().KeyShift) { s.selectionEnd = std::max(a, s.selectionStart); s.selectionStart = std::min(a, s.selectionStart); }
                            else s.selectionStart = s.selectionEnd = a;
                        }
                        if (ImGui::IsItemHovered() && ImGui::IsMouseDoubleClicked(ImGuiMouseButton_Left) && spec.value("editable", true)) {
                            editing = true;
                            editAddr = a;
                            std::snprintf(editBuf, sizeof editBuf, "%02X", b);
                        }
                    }
                    std::string ascii;
                    for (int c = 0; c < 16; c++) {
                        size_t idx = size_t(ra + u32(c) - first);
                        u8 b = idx < data.size() ? data[idx] : 0;
                        ascii += (b >= 0x20 && b < 0x7f) ? char(b) : '.';
                    }
                    ImGui::SameLine(cw * (10 + 16 * 3 + 3));
                    ImGui::TextUnformatted(ascii.c_str());
                }
            }
            ImGui::EndChild();
        }
    };

    // ---- data inspector (port of ImHex's: the bytes at the cursor read as each type) --------------------
    struct InspectorView : View {
        void draw(Studio &s) override {
            needAttach(s);
            if (!link().connected()) return;
            auto d = s.machine.read(s.cursor, 32);
            if (d.size() < 8) return;
            auto rd = [&](int n) { u32 v = 0; for (int i = n - 1; i >= 0; i--) v = (v << 8) | d[i]; return v; };
            float f;
            u32 w = rd(4);
            std::memcpy(&f, &w, 4);
            std::string str;
            for (u8 c : d) { if (c < 0x20 || c >= 0x7f) break; str += char(c); }
            ImGui::Text("at %08X (little-endian)", s.cursor);
            if (ImGui::BeginTable("insp", 2, ImGuiTableFlags_RowBg | ImGuiTableFlags_BordersInnerV)) {
                auto row = [](const char *k, const std::string &v) {
                    ImGui::TableNextRow(); ImGui::TableNextColumn(); ImGui::TextDisabled("%s", k);
                    ImGui::TableNextColumn(); ImGui::TextUnformatted(v.c_str());
                };
                char b[64];
                std::snprintf(b, sizeof b, "%u / %d", rd(1), int8_t(rd(1))); row("u8 / i8", b);
                std::snprintf(b, sizeof b, "%u / %d", rd(2), int16_t(rd(2))); row("u16 / i16", b);
                std::snprintf(b, sizeof b, "%u / %d", w, int32_t(w)); row("u32 / i32", b);
                std::snprintf(b, sizeof b, "0x%08X", w); row("hex32", b);
                std::snprintf(b, sizeof b, "%d", int32_t(w) >> 8); row("i32 >> 8 (Crash fixed)", b);
                std::snprintf(b, sizeof b, "%.4f", double(int32_t(w)) / 4096.0); row("1.19.12 fixed (GTE)", b);
                std::snprintf(b, sizeof b, "%g", double(f)); row("float32", b);
                row("pointer", (w >= 0x80000000 && w < 0x80200000) ? "RAM " + hex32(w) : "-");
                row("ASCII", "\"" + str + "\"");
                ImGui::EndTable();
            }
            if (s.machine.read(s.cursor, 4).size() == 4 && w >= 0x80000000 && w < 0x80200000 && ImGui::Button("Follow pointer"))
                s.gotoRequest = w;
        }
    };

    // ---- live RAM fields (game state straight from memory) ---------------------------------------------
    struct MemWatchView : View {
        void draw(Studio &s) override {
            needAttach(s);
            if (!link().connected()) return;
            if (!ImGui::BeginTable("mw", 3, ImGuiTableFlags_RowBg | ImGuiTableFlags_BordersInnerV)) return;
            ImGui::TableSetupColumn("Field");
            ImGui::TableSetupColumn("Value");
            ImGui::TableSetupColumn("Address");
            ImGui::TableHeadersRow();
            for (const auto &f : spec.value("fields", nlohmann::json::array())) {
                u32 a = parseHex(f.value("addr", "0"));
                bool ok = true;
                if (f.value("deref", false)) {
                    auto p = s.machine.read(a, 4);
                    u32 ptr = p.size() == 4 ? u32(p[0] | p[1] << 8 | p[2] << 16 | u32(p[3]) << 24) : 0;
                    ok = ptr >= 0x80000000 && ptr < 0x80200000;
                    a = ptr + parseHex(f.value("offset", "0"));
                }
                std::string type = f.value("type", "u32");
                int n = type == "u8" ? 1 : (type == "u16" || type == "i16") ? 2 : 4;
                auto d = ok ? s.machine.read(a, size_t(n)) : std::vector<u8>{};
                std::string val = "-";
                if (int(d.size()) == n) {
                    u32 v = 0;
                    for (int i = n - 1; i >= 0; i--) v = (v << 8) | d[i];
                    long long x = type == "i32" ? (long long)int32_t(v) : type == "i16" ? (long long)int16_t(v) : (long long)v;
                    x >>= f.value("shift", 0);
                    char b[32];
                    if (type == "hex32") std::snprintf(b, sizeof b, "%08X", v); else std::snprintf(b, sizeof b, "%lld", x);
                    val = b;
                    if (f.contains("names") && f["names"].contains(std::to_string(x))) val += "  " + f["names"][std::to_string(x)].get<std::string>();
                }
                ImGui::TableNextRow();
                ImGui::TableNextColumn(); ImGui::TextUnformatted(f.value("label", "?").c_str());
                ImGui::TableNextColumn(); ImGui::TextUnformatted(val.c_str());
                ImGui::TableNextColumn();
                std::string as = ok ? hex32(a) : "(null pointer)";
                if (ImGui::Selectable(as.c_str())) s.gotoRequest = a;
            }
            ImGui::EndTable();
        }
    };

    // ---- bus renderers --------------------------------------------------------------------------------
    static const nlohmann::json *latestOf(Studio &s, const nlohmann::json &spec) {
        auto it = s.latest.find(spec.value("kind", ""));
        if (it == s.latest.end()) { ImGui::TextDisabled("Waiting for '%s' events", spec.value("kind", "").c_str()); return nullptr; }
        return &it->second;
    }

    struct FrameView : View {
        GLuint tex = 0;
        int w = 0, h = 0;
        fs::file_time_type stamp{};
        std::string session;
        void draw(Studio &s) override {
            if (s.session.empty()) { ImGui::TextDisabled("No session"); return; }
            fs::path p = observatoryRoot() / "bus" / s.session / spec.value("file", std::string("frame.ppm"));
            std::error_code ec;
            auto t = fs::last_write_time(p, ec);
            if (!ec && (t != stamp || session != s.session)) {
                stamp = t;
                session = s.session;
                std::ifstream f(p, std::ios::binary);
                std::string magic;
                int mx = 0;
                f >> magic >> w >> h >> mx;
                f.get();
                if (magic == "P6" && w > 0 && h > 0) {
                    std::vector<u8> rgb(size_t(w) * h * 3);
                    f.read(reinterpret_cast<char *>(rgb.data()), std::streamsize(rgb.size()));
                    if (!tex) glGenTextures(1, &tex);
                    glBindTexture(GL_TEXTURE_2D, tex);
                    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
                    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
                    glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
                    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGB, w, h, 0, GL_RGB, GL_UNSIGNED_BYTE, rgb.data());
                }
            }
            if (!tex) { ImGui::TextDisabled("No picture yet"); return; }
            ImVec2 av = ImGui::GetContentRegionAvail();
            float aspect = spec.value("aspect", 0.0f);
            if (aspect <= 0) aspect = float(w) / float(h);   // 0 = the image's own shape
            float wv = av.x, hv = wv / aspect;
            if (hv > av.y) { hv = av.y; wv = hv * aspect; }
            ImGui::Image(ImTextureRef(ImTextureID(intptr_t(tex))), ImVec2(wv, hv));
            ImGui::TextDisabled("%dx%d", w, h);
        }
    };

    struct KVView : View {
        void draw(Studio &s) override {
            const auto *ev = latestOf(s, spec);
            if (!ev) return;
            if (ImGui::BeginTable("kv", 2, ImGuiTableFlags_RowBg)) {
                for (const auto &[label, path] : spec.value("fields", nlohmann::json::object()).items()) {
                    ImGui::TableNextRow();
                    ImGui::TableNextColumn(); ImGui::TextDisabled("%s", label.c_str());
                    ImGui::TableNextColumn(); ImGui::TextUnformatted(jsonShow(jsonAt(*ev, path.get<std::string>())).c_str());
                }
                ImGui::EndTable();
            }
        }
    };

    struct BarsView : View {
        void draw(Studio &s) override {
            const auto *ev = latestOf(s, spec);
            if (!ev) return;
            std::vector<std::string> names;
            std::vector<double> vals;
            if (spec.contains("path")) {
                if (const auto *o = jsonAt(*ev, spec["path"]); o && o->is_object())
                    for (const auto &[k, v] : o->items()) if (v.is_number()) { names.push_back(k); vals.push_back(v.get<double>()); }
            } else {
                for (const auto &[label, path] : spec.value("fields", nlohmann::json::object()).items())
                    if (const auto *v = jsonAt(*ev, path.get<std::string>()); v && v->is_number()) { names.push_back(label); vals.push_back(v->get<double>()); }
            }
            if (vals.empty()) { ImGui::TextDisabled("No numeric values at the configured path"); return; }
            std::string hl;
            if (spec.contains("highlight")) hl = jsonShow(jsonAt(*ev, spec["highlight"]));
            if (const auto *t = jsonAt(*ev, spec.value("text", "text"))) ImGui::TextWrapped("%s", jsonShow(t).c_str());
            std::vector<const char *> labels;
            for (auto &n : names) labels.push_back(n.c_str());
            std::vector<double> pos(vals.size());
            for (size_t i = 0; i < pos.size(); i++) pos[i] = double(i);
            if (ImPlot::BeginPlot("##bars", ImVec2(-1, -1), ImPlotFlags_NoLegend | ImPlotFlags_NoMouseText)) {
                double mx = spec.value("max", 0.0);
                for (double v : vals) mx = std::max(mx, v);
                ImPlot::SetupAxes(nullptr, nullptr, ImPlotAxisFlags_NoGridLines, ImPlotAxisFlags_NoGridLines);
                ImPlot::SetupAxisLimits(ImAxis_X1, 0, mx > 0 ? mx : 1, ImPlotCond_Always);
                ImPlot::SetupAxisTicks(ImAxis_Y1, pos.data(), int(pos.size()), labels.data());
                ImPlot::SetupAxisLimits(ImAxis_Y1, -0.6, double(vals.size()) - 0.4, ImPlotCond_Always);
                for (size_t i = 0; i < vals.size(); i++) {
                    ImPlot::SetNextFillStyle(names[i] == hl ? ImVec4(1.0f, 0.78f, 0.25f, 1) : ImPlot::GetColormapColor(0));
                    ImPlot::PlotBars(names[i].c_str(), &vals[i], &pos[i], 1, 0.7, ImPlotBarsFlags_Horizontal);
                    char t[32];
                    std::snprintf(t, sizeof t, "%.2f", vals[i]);
                    ImPlot::PlotText(t, vals[i], pos[i], ImVec2(18, 0));
                }
                for (const auto &th : spec.value("thresholds", nlohmann::json::array())) {
                    double x = th.get<double>();
                    ImPlot::SetNextLineStyle(ImVec4(1, 1, 1, 0.5f));
                    ImPlot::PlotInfLines("##th", &x, 1);
                }
                ImPlot::EndPlot();
            }
        }
    };

    struct LineView : View {
        void draw(Studio &s) override {
            auto it = s.byKind.find(spec.value("kind", ""));
            if (it == s.byKind.end()) { ImGui::TextDisabled("Waiting for '%s' events", spec.value("kind", "").c_str()); return; }
            std::vector<double> xs, ys;
            std::string xpath = spec.value("x", "field"), ypath = spec.value("path", "");
            size_t window = spec.value("window", 600);
            size_t from = it->second.size() > window ? it->second.size() - window : 0;
            for (size_t i = from; i < it->second.size(); i++) {
                const auto *x = jsonAt(it->second[i], xpath), *y = jsonAt(it->second[i], ypath);
                if (x && y && x->is_number() && y->is_number()) { xs.push_back(x->get<double>()); ys.push_back(y->get<double>()); }
            }
            if (ys.empty()) return;
            ImGui::Text("latest %.2f", ys.back());
            if (ImPlot::BeginPlot("##line", ImVec2(-1, -1), ImPlotFlags_NoLegend)) {
                ImPlot::SetupAxes(xpath.c_str(), nullptr, ImPlotAxisFlags_AutoFit, ImPlotAxisFlags_AutoFit);
                ImPlot::PlotLine(spec.value("title", "").c_str(), xs.data(), ys.data(), int(ys.size()));
                ImPlot::EndPlot();
            }
        }
    };

    struct ChecklistView : View {
        void draw(Studio &s) override {
            auto it = s.byKind.find(spec.value("kind", ""));
            if (it == s.byKind.end()) { ImGui::TextDisabled("Waiting for '%s' events", spec.value("kind", "").c_str()); return; }
            std::map<std::string, const nlohmann::json *> rows;
            for (const auto &e : it->second) rows[jsonShow(jsonAt(e, spec.value("name", "name")))] = &e;
            for (const auto &[name, e] : rows) {
                const auto *ok = jsonAt(*e, spec.value("ok", "ok"));
                bool pass = ok && ok->is_boolean() && ok->get<bool>();
                ImGui::TextColored(pass ? ImVec4(0.4f, 0.9f, 0.45f, 1) : ImVec4(1, 0.4f, 0.4f, 1), pass ? "PASS" : "FAIL");
                ImGui::SameLine();
                ImGui::TextWrapped("%s", jsonShow(jsonAt(*e, spec.value("text", "text"))).c_str());
            }
        }
    };

    struct LogView : View {
        char filter[64] = "";
        void draw(Studio &s) override {
            ImGui::SetNextItemWidth(200);
            ImGui::InputTextWithHint("##f", "filter", filter, sizeof filter);
            auto kinds = spec.value("kinds", nlohmann::json::array());
            ImGui::BeginChild("log");
            for (auto i = s.log.rbegin(); i != s.log.rend(); ++i) {
                std::string kind = i->value("kind", ""), text = i->value("text", "");
                if (!kinds.empty() && std::find(kinds.begin(), kinds.end(), kind) == kinds.end()) continue;
                if (filter[0] && text.find(filter) == std::string::npos && kind.find(filter) == std::string::npos) continue;
                ImGui::TextDisabled("%-10s", kind.c_str());
                ImGui::SameLine();
                ImGui::TextWrapped("%s", text.c_str());
            }
            ImGui::EndChild();
        }
    };

    // ---- snapshots: save the whole machine, rewind to it, drop it -------------------------------------
    struct SnapshotsView : View {
        char label[48] = "";
        void draw(Studio &s) override {
            needAttach(s);
            if (!link().connected()) return;
            if (s.machine.crash.is_object()) {
                const auto &c = s.machine.crash;
                ImGui::TextColored(ImVec4(1, 0.4f, 0.4f, 1), "CRASH %s at PC %s, address %s, field %d", c.value("what", "").c_str(),
                                   c.value("pc", "").c_str(), c.value("addr", "").c_str(), c.value("field", 0));
                ImGui::Separator();
            }
            ImGui::SetNextItemWidth(160);
            ImGui::InputTextWithHint("##label", "label", label, sizeof label);
            ImGui::SameLine();
            if (ImGui::Button("Save snapshot")) {
                nlohmann::json a = nlohmann::json::object();
                if (label[0]) a["label"] = std::string(label);
                link().request("snapshot_save", a);
                label[0] = 0;
                s.lastRefresh = {};
            }
            if (!ImGui::BeginTable("snaps", 4, ImGuiTableFlags_RowBg | ImGuiTableFlags_BordersInnerV)) return;
            ImGui::TableSetupColumn("Field", ImGuiTableColumnFlags_WidthFixed, 60);
            ImGui::TableSetupColumn("PC", ImGuiTableColumnFlags_WidthFixed, 80);
            ImGui::TableSetupColumn("Label");
            ImGui::TableSetupColumn("", ImGuiTableColumnFlags_WidthFixed, 120);
            ImGui::TableHeadersRow();
            for (const auto &sn : s.machine.snapshots) {
                int id = sn.value("id", 0);
                ImGui::PushID(id);
                ImGui::TableNextRow();
                ImGui::TableNextColumn(); ImGui::Text("%d", sn.value("field", 0));
                ImGui::TableNextColumn(); ImGui::TextUnformatted(sn.value("pc", "").c_str());
                ImGui::TableNextColumn(); ImGui::TextUnformatted(sn.value("label", "").c_str());
                ImGui::TableNextColumn();
                if (ImGui::SmallButton("Rewind")) { s.machine.crash = nullptr; link().request("snapshot_load", {{"snapshot", id}}); s.lastRefresh = {}; }
                ImGui::SameLine();
                if (ImGui::SmallButton("Drop")) { link().request("snapshot_drop", {{"snapshot", id}}); s.lastRefresh = {}; }
                ImGui::PopID();
            }
            ImGui::EndTable();
        }
    };

    // ---- pad: hold buttons on the emulated controller ---------------------------------------------------
    struct PadView : View {
        bool held[16] = {};
        void draw(Studio &s) override {
            needAttach(s);
            if (!link().connected()) return;
            static const char *names[] = {"up", "down", "left", "right", "cross", "square", "circle", "triangle",
                                          "start", "select", "l1", "r1", "l2", "r2"};
            bool changed = false;
            for (int i = 0; i < 14; i++) {
                if (i % 4) ImGui::SameLine();
                if (ImGui::Checkbox(names[i], &held[i])) changed = true;
            }
            if (ImGui::Button("Release all")) { std::fill(std::begin(held), std::end(held), false); changed = true; }
            if (changed) {
                std::string spec;
                for (int i = 0; i < 14; i++) if (held[i]) spec += (spec.empty() ? "" : "+") + std::string(names[i]);
                link().request("pad", {{"buttons", spec.empty() ? "none" : spec}});
            }
        }
    };

    std::unique_ptr<View> makeView(const std::string &type) {
        if (type == "snapshots") return std::make_unique<SnapshotsView>();
        if (type == "pad") return std::make_unique<PadView>();
        if (type == "sessions") return std::make_unique<SessionsView>();
        if (type == "controls") return std::make_unique<ControlsView>();
        if (type == "registers") return std::make_unique<RegistersView>();
        if (type == "disassembly") return std::make_unique<DisasmView>();
        if (type == "hex") return std::make_unique<HexView>();
        if (type == "inspector") return std::make_unique<InspectorView>();
        if (type == "memwatch") return std::make_unique<MemWatchView>();
        if (type == "frame") return std::make_unique<FrameView>();
        if (type == "kv") return std::make_unique<KVView>();
        if (type == "bars") return std::make_unique<BarsView>();
        if (type == "line") return std::make_unique<LineView>();
        if (type == "checklist") return std::make_unique<ChecklistView>();
        if (type == "log") return std::make_unique<LogView>();
        return nullptr;
    }

}
