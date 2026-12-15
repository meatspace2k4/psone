#pragma once
// PSone Studio: a standalone port of ImHex's interface (Dear ImGui docking, ImHex theme, hex editor,
// disassembly, data inspector) rebuilt around the psone emulator: live debugging over the debug protocol
// and the automation dashboard from the observatory bus. Every view is declared by a JSON mod in
// studio/mods/ and hot-reloaded, so agents can change the UI without rebuilding.
#include "link.hpp"

#include <imgui.h>
#include <nlohmann/json.hpp>

#include <chrono>
#include <cstdint>
#include <filesystem>
#include <map>
#include <memory>
#include <string>
#include <vector>

namespace psone {

    using u8 = uint8_t;
    using u32 = uint32_t;

    // Live view of one emulator: sampled memory windows and registers, refreshed a few times a second.
    struct Machine {
        bool stopped = false;
        u32 pc = 0;
        nlohmann::json regs;
        nlohmann::json breakpoints = nlohmann::json::array();
        std::string status = "Not attached";
        std::vector<nlohmann::json> events; // debug events (stopped, attached, rewound)
        nlohmann::json crash;               // last crash stop, if any
        nlohmann::json snapshots = nlohmann::json::array();

        // memory fetched on request, cached per refresh
        std::vector<u8> read(u32 addr, size_t len);
        void invalidate() { m_cache.clear(); }

    private:
        std::map<std::pair<u32, size_t>, std::vector<u8>> m_cache;
    };

    // What every view can reach.
    struct Studio {
        std::filesystem::path root;          // studio/
        std::vector<Session> sessions;       // observatory bus
        std::string session;                 // selected session id
        Machine machine;
        std::chrono::steady_clock::time_point lastRefresh{};

        // cursor shared by hex editor, inspector and disassembly
        u32 cursor = 0x80000000;
        u32 selectionStart = 0x80000000, selectionEnd = 0x80000000;
        u32 gotoRequest = 0;                 // set to jump the hex editor
        bool debugPolling = false;           // query the emulator (regs, memory, snapshots): only while debugging

        // bus events of the selected session
        std::map<std::string, nlohmann::json> latest;
        std::map<std::string, std::vector<nlohmann::json>> byKind;
        std::vector<nlohmann::json> log;
        std::streamoff eventsOffset = 0;

        void attach(const Session &s);
        void refresh();                      // pull registers, breakpoints, events, bus lines
        const Session *selected() const;
    };

    // A view is a dockable window built from a mod file.
    struct View {
        virtual ~View() = default;
        std::string title;
        bool open = true;
        nlohmann::json spec;                 // the mod JSON that created it
        virtual void draw(Studio &s) = 0;
    };

    // Renderer types a mod may name in "type". Adding one is the only change that needs C++.
    std::unique_ptr<View> makeView(const std::string &type);

    // ImHex theme loader (themes/*.json in ImHex's own format)
    bool loadImHexTheme(const std::filesystem::path &path, std::string &error);

    // helpers
    const nlohmann::json *jsonAt(const nlohmann::json &j, const std::string &dottedPath);
    std::string jsonShow(const nlohmann::json *v);
    u32 parseHex(const std::string &s);
    std::string hex32(u32 v);

}
