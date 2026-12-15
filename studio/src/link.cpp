#include "link.hpp"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <sys/socket.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <fstream>

namespace psone {

    namespace fs = std::filesystem;

    fs::path observatoryRoot() {
        if (const char *e = std::getenv("PSONE_OBSERVATORY"))
            return e;
        return "/Users/johusha/Developer/psone/observatory";
    }

    static bool pidAlive(int pid) { return pid > 0 && (::kill(pid, 0) == 0 || errno == EPERM); }

    std::vector<Session> listSessions() {
        std::vector<Session> out;
        std::error_code ec;
        for (const auto &e : fs::directory_iterator(observatoryRoot() / "bus", ec)) {
            if (!e.is_directory()) continue;
            Session s;
            s.id = e.path().filename().string();
            s.dir = e.path();
            if (std::ifstream m(s.dir / "meta.json"); m) s.meta = nlohmann::json::parse(m, nullptr, false);
            if (std::ifstream d(s.dir / "debug.json"); d) {
                auto j = nlohmann::json::parse(d, nullptr, false);
                if (j.is_object()) {
                    s.debugPort = j.value("port", 0);
                    s.live = pidAlive(j.value("pid", 0));
                }
            }
            if (!s.live && s.meta.is_object())
                s.live = pidAlive(s.meta.value("pid", 0)) || pidAlive(s.meta.value("child_pid", 0));
            out.push_back(std::move(s));
        }
        std::sort(out.begin(), out.end(), [](const Session &a, const Session &b) { return a.id > b.id; });
        return out;
    }

    DebugLink::~DebugLink() { disconnect(); }

    bool DebugLink::connect(int port, std::string &error) {
        disconnect();
        int fd = ::socket(AF_INET, SOCK_STREAM, 0);
        sockaddr_in a{};
        a.sin_family = AF_INET;
        a.sin_port = htons(uint16_t(port));
        a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        if (::connect(fd, reinterpret_cast<sockaddr *>(&a), sizeof a) != 0) {
            error = "cannot connect to 127.0.0.1:" + std::to_string(port);
            ::close(fd);
            return false;
        }
        m_fd = fd;
        m_buffer.clear();
        return true;
    }

    void DebugLink::disconnect() {
        if (m_fd >= 0) ::close(m_fd);
        m_fd = -1;
    }

    bool DebugLink::readLine(std::string &out, int timeoutMs) {
        auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeoutMs);
        for (;;) {
            if (auto nl = m_buffer.find('\n'); nl != std::string::npos) {
                out = m_buffer.substr(0, nl);
                m_buffer.erase(0, nl + 1);
                return true;
            }
            int left = int(std::chrono::duration_cast<std::chrono::milliseconds>(deadline - std::chrono::steady_clock::now()).count());
            if (left <= 0 || m_fd < 0) return false;
            pollfd p{m_fd, POLLIN, 0};
            if (::poll(&p, 1, left) <= 0) return false;
            char buf[65536];
            ssize_t n = ::recv(m_fd, buf, sizeof buf, 0);
            if (n <= 0) { disconnect(); return false; }
            m_buffer.append(buf, size_t(n));
        }
    }

    std::optional<nlohmann::json> DebugLink::request(const std::string &cmd, nlohmann::json args, int timeoutMs) {
        std::scoped_lock lock(m_mutex);
        if (m_fd < 0) return std::nullopt;
        int id = m_nextId++;
        args["cmd"] = cmd;
        args["id"] = id;
        std::string line = args.dump() + "\n";
        if (::send(m_fd, line.data(), line.size(), 0) != ssize_t(line.size())) { disconnect(); return std::nullopt; }
        std::string in;
        while (readLine(in, timeoutMs)) {
            auto j = nlohmann::json::parse(in, nullptr, false);
            if (!j.is_object()) continue;
            if (j.contains("event")) { m_events.push_back(j); continue; }
            if (j.value("id", -1) == id) return j;
        }
        return std::nullopt;
    }

    std::vector<nlohmann::json> DebugLink::takeEvents() {
        std::scoped_lock lock(m_mutex);
        std::string in;
        while (m_fd >= 0 && readLine(in, 0)) {
            auto j = nlohmann::json::parse(in, nullptr, false);
            if (j.is_object() && j.contains("event")) m_events.push_back(j);
        }
        std::vector<nlohmann::json> out(m_events.begin(), m_events.end());
        m_events.clear();
        return out;
    }

    std::vector<uint8_t> DebugLink::readMemory(uint32_t addr, size_t len) {
        std::vector<uint8_t> out;
        char a[16];
        std::snprintf(a, sizeof a, "%08x", addr);
        auto r = request("mem", {{"addr", a}, {"len", len}});
        if (!r || !r->value("ok", false)) return out;
        const std::string hex = r->value("hex", "");
        out.reserve(hex.size() / 2);
        for (size_t i = 0; i + 1 < hex.size(); i += 2) out.push_back(uint8_t(std::stoul(hex.substr(i, 2), nullptr, 16)));
        return out;
    }

    DebugLink &link() {
        static DebugLink l;
        return l;
    }

}
