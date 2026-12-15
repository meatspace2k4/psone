#pragma once
// Client for the emulator's debug server (emu/debug.c). Protocol: observatory/plugins/debugger/protocol.json.
// One JSON object per line over TCP; requests carry an id, replies echo it, events have "event".
#include <nlohmann/json.hpp>

#include <deque>
#include <filesystem>
#include <mutex>
#include <optional>
#include <string>
#include <vector>

namespace psone {

    // A run published on the observatory bus: <bus>/<id>/{meta.json,events.jsonl,frame.ppm,debug.json,control.jsonl}
    struct Session {
        std::string id;
        std::filesystem::path dir;
        nlohmann::json meta;
        bool live = false;     // its process (or emulator child) is still running
        int debugPort = 0;     // from debug.json, 0 when the emulator has no debug server
    };

    std::filesystem::path observatoryRoot();          // $PSONE_OBSERVATORY or the repo's observatory/
    std::vector<Session> listSessions();              // newest first

    class DebugLink {
    public:
        ~DebugLink();
        bool connect(int port, std::string &error);
        void disconnect();
        [[nodiscard]] bool connected() const { return m_fd >= 0; }

        // send {"cmd":cmd, ...args}; wait up to timeoutMs for the matching reply
        std::optional<nlohmann::json> request(const std::string &cmd, nlohmann::json args = nlohmann::json::object(), int timeoutMs = 1000);
        std::vector<nlohmann::json> takeEvents();      // async events received so far
        std::vector<uint8_t> readMemory(uint32_t addr, size_t len);  // via "mem"

    private:
        bool readLine(std::string &out, int timeoutMs);

        int m_fd = -1;
        int m_nextId = 1;
        std::string m_buffer;
        std::deque<nlohmann::json> m_events;
        std::mutex m_mutex;
    };

    DebugLink &link();   // the plugin's shared connection

}
