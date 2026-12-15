// Port of ImHex's theme loading: reads ImHex theme JSON (themes/dark.json is ImHex's own file) and applies
// its "imgui" colours and styles. Colour names map to ImGuiCol_* exactly as in ImHex's themes.cpp.
// A leading '*' marks a colour derived from the theme accent; it's applied as written.
#include "studio.hpp"

#include <fstream>

namespace psone {

    static const std::pair<const char *, ImGuiCol> s_colors[] = {
        {"text", ImGuiCol_Text}, {"text-disabled", ImGuiCol_TextDisabled}, {"window-background", ImGuiCol_WindowBg},
        {"child-background", ImGuiCol_ChildBg}, {"popup-background", ImGuiCol_PopupBg}, {"border", ImGuiCol_Border},
        {"border-shadow", ImGuiCol_BorderShadow}, {"frame-background", ImGuiCol_FrameBg},
        {"frame-background-hovered", ImGuiCol_FrameBgHovered}, {"frame-background-active", ImGuiCol_FrameBgActive},
        {"title-background", ImGuiCol_TitleBg}, {"title-background-active", ImGuiCol_TitleBgActive},
        {"title-background-collapse", ImGuiCol_TitleBgCollapsed}, {"menu-bar-background", ImGuiCol_MenuBarBg},
        {"scrollbar-background", ImGuiCol_ScrollbarBg}, {"scrollbar-grab", ImGuiCol_ScrollbarGrab},
        {"scrollbar-grab-hovered", ImGuiCol_ScrollbarGrabHovered}, {"scrollbar-grab-active", ImGuiCol_ScrollbarGrabActive},
        {"check-mark", ImGuiCol_CheckMark}, {"slider-grab", ImGuiCol_SliderGrab}, {"slider-grab-active", ImGuiCol_SliderGrabActive},
        {"button", ImGuiCol_Button}, {"button-hovered", ImGuiCol_ButtonHovered}, {"button-active", ImGuiCol_ButtonActive},
        {"header", ImGuiCol_Header}, {"header-hovered", ImGuiCol_HeaderHovered}, {"header-active", ImGuiCol_HeaderActive},
        {"separator", ImGuiCol_Separator}, {"separator-hovered", ImGuiCol_SeparatorHovered},
        {"separator-active", ImGuiCol_SeparatorActive}, {"resize-grip", ImGuiCol_ResizeGrip},
        {"resize-grip-hovered", ImGuiCol_ResizeGripHovered}, {"resize-grip-active", ImGuiCol_ResizeGripActive},
        {"input-text-cursor", ImGuiCol_InputTextCursor}, {"tab", ImGuiCol_Tab}, {"tab-hovered", ImGuiCol_TabHovered},
        {"tab-active", ImGuiCol_TabSelected}, {"tab-active-overline", ImGuiCol_TabSelectedOverline},
        {"tab-unfocused", ImGuiCol_TabDimmed}, {"tab-unfocused-active", ImGuiCol_TabDimmedSelected},
        {"tab-unfocused-active-overline", ImGuiCol_TabDimmedSelectedOverline}, {"docking-preview", ImGuiCol_DockingPreview},
        {"docking-empty-background", ImGuiCol_DockingEmptyBg}, {"plot-lines", ImGuiCol_PlotLines},
        {"plot-lines-hovered", ImGuiCol_PlotLinesHovered}, {"plot-histogram", ImGuiCol_PlotHistogram},
        {"plot-histogram-hovered", ImGuiCol_PlotHistogramHovered}, {"table-header-background", ImGuiCol_TableHeaderBg},
        {"table-border-strong", ImGuiCol_TableBorderStrong}, {"table-border-light", ImGuiCol_TableBorderLight},
        {"table-row-background", ImGuiCol_TableRowBg}, {"table-row-background-alt", ImGuiCol_TableRowBgAlt},
        {"text-link", ImGuiCol_TextLink}, {"text-selected-background", ImGuiCol_TextSelectedBg},
        {"drag-drop-target", ImGuiCol_DragDropTarget}, {"nav-highlight", ImGuiCol_NavCursor},
        {"nav-windowing-highlight", ImGuiCol_NavWindowingHighlight}, {"nav-windowing-background", ImGuiCol_NavWindowingDimBg},
        {"modal-window-dim-background", ImGuiCol_ModalWindowDimBg},
    };

    static bool parseColor(std::string s, ImVec4 &out) {
        if (!s.empty() && s[0] == '*') s.erase(0, 1);
        if (s.size() != 9 || s[0] != '#') return false;
        unsigned v = unsigned(std::stoul(s.substr(1), nullptr, 16));
        out = ImVec4(float((v >> 24) & 0xff) / 255.f, float((v >> 16) & 0xff) / 255.f, float((v >> 8) & 0xff) / 255.f,
                     float(v & 0xff) / 255.f);
        return true;
    }

    bool loadImHexTheme(const std::filesystem::path &path, std::string &error) {
        std::ifstream f(path);
        auto j = nlohmann::json::parse(f, nullptr, false);
        if (!j.is_object()) { error = "cannot parse " + path.string(); return false; }
        ImGui::StyleColorsDark();
        ImGuiStyle &st = ImGui::GetStyle();
        if (auto *c = jsonAt(j, "colors.imgui"); c && c->is_object())
            for (const auto &[name, col] : s_colors)
                if (c->contains(name)) parseColor((*c)[name].get<std::string>(), st.Colors[col]);
        if (auto *s = jsonAt(j, "styles.imgui"); s && s->is_object()) {
            auto f1 = [&](const char *k, float &v) { if (s->contains(k)) v = (*s)[k].get<float>(); };
            auto f2 = [&](const char *k, ImVec2 &v) {
                if (s->contains(k) && (*s)[k].is_array()) v = ImVec2((*s)[k][0].get<float>(), (*s)[k][1].get<float>());
            };
            f1("alpha", st.Alpha); f1("disabled-alpha", st.DisabledAlpha);
            f2("window-padding", st.WindowPadding); f1("window-rounding", st.WindowRounding);
            f1("window-border-size", st.WindowBorderSize); f2("window-min-size", st.WindowMinSize);
            f2("window-title-align", st.WindowTitleAlign); f1("child-rounding", st.ChildRounding);
            f1("child-border-size", st.ChildBorderSize); f1("popup-rounding", st.PopupRounding);
            f1("popup-border-size", st.PopupBorderSize); f2("frame-padding", st.FramePadding);
            f1("frame-rounding", st.FrameRounding); f1("frame-border-size", st.FrameBorderSize);
            f2("item-spacing", st.ItemSpacing); f2("item-inner-spacing", st.ItemInnerSpacing);
            f2("cell-padding", st.CellPadding); f1("indent-spacing", st.IndentSpacing);
            f1("scrollbar-size", st.ScrollbarSize); f1("scrollbar-rounding", st.ScrollbarRounding);
            f1("grab-min-size", st.GrabMinSize); f1("grab-rounding", st.GrabRounding); f1("tab-rounding", st.TabRounding);
        }
        return true;
    }

}
