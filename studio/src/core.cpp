#include "studio.hpp"

#include <fstream>
#include <sstream>

namespace psone {

    const nlohmann::json *jsonAt(const nlohmann::json &j, const std::string &path) {
        const nlohmann::json *cur = &j;
        std::stringstream ss(path);
        std::string part;
        while (std::getline(ss, part, '.')) {
            if (!cur->is_object() || !cur->contains(part)) return nullptr;
            cur = &(*cur)[part];
        }
        return cur;
    }

    std::string jsonShow(const nlohmann::json *v) {
        if (!v || v->is_null()) return "-";
        if (v->is_string()) return v->get<std::string>();
        if (v->is_number_float()) {
            char b[32];
            std::snprintf(b, sizeof b, "%.3f", v->get<double>());
            return b;
        }
        return v->dump();
    }

    u32 parseHex(const std::string &s) { return u32(std::strtoul(s.c_str(), nullptr, 16)); }

    std::string hex32(u32 v) {
        char b[16];
        std::snprintf(b, sizeof b, "%08X", v);
        return b;
    }

    std::vector<u8> Machine::read(u32 addr, size_t len) {
        auto key = std::make_pair(addr, len);
        if (auto it = m_cache.find(key); it != m_cache.end()) return it->second;
        std::vector<u8> out;
        for (size_t done = 0; done < len;) {
            size_t n = std::min<size_t>(len - done, 16384);
            auto part = link().readMemory(addr + u32(done), n);
            if (part.empty()) break;
            out.insert(out.end(), part.begin(), part.end());
            done += n;
        }
        m_cache[key] = out;
        return out;
    }

    const Session *Studio::selected() const {
        for (const auto &s : sessions) if (s.id == session) return &s;
        return nullptr;
    }

    void Studio::attach(const Session &s) {
        session = s.id;
        eventsOffset = 0;
        latest.clear();
        byKind.clear();
        log.clear();
        link().disconnect();
        machine = Machine{};
        if (s.debugPort && debugPolling) {
            std::string err;
            if (link().connect(s.debugPort, err)) machine.status = "Attached to port " + std::to_string(s.debugPort);
            else machine.status = err;
        } else {
            machine.status = "This session has no debug server (bus data only)";
        }
        lastRefresh = {};
    }

    void Studio::refresh() {
        auto now = std::chrono::steady_clock::now();
        if (now - lastRefresh < std::chrono::milliseconds(200)) return;
        lastRefresh = now;
        machine.invalidate();
        // after a rewind the emulator process changes and connections drop: reconnect to the same port
        if (debugPolling && !link().connected() && !session.empty()) {
            for (const auto &s : listSessions())
                if (s.id == session && s.debugPort) { std::string err; link().connect(s.debugPort, err); }
        }
        if (!debugPolling) {
            // not debugging: don't hold a connection to the emulator at all (every request costs it time)
            if (link().connected()) link().disconnect();
            machine.status = "Debugger polling off (Debug menu)";
        }
        if (debugPolling && link().connected()) {
            for (auto &e : link().takeEvents()) {
                std::string ev = e.value("event", "");
                if (ev == "stopped" && e.value("reason", "") == "crash")
                    machine.status = "CRASH: " + e.value("what", "") + " at " + e.value("pc", "") + " (addr " +
                                     e.value("addr", "") + "), field " + std::to_string(e.value("field", 0));
                else if (ev == "stopped")
                    machine.status = "Stopped (" + e.value("reason", "") + ") at " + e.value("pc", "") + ", field " +
                                     std::to_string(e.value("field", 0));
                else if (ev == "rewound") {
                    machine.status = "Rewound to snapshot " + std::to_string(e.value("snapshot", 0)) + " (field " +
                                     std::to_string(e.value("field", 0)) + ")";
                    link().disconnect();
                }
                if (ev == "stopped" && e.value("reason", "") == "crash") machine.crash = e;
                machine.events.push_back(std::move(e));
            }
            if (!link().connected()) return;
            if (auto r = link().request("regs"); r && r->value("ok", false)) {
                machine.regs = *r;
                machine.stopped = r->value("stopped", false);
                machine.pc = parseHex(r->value("pc", "0"));
                if (!machine.stopped) machine.status = "Running, field " + std::to_string(r->value("field", 0));
            }
            if (auto r = link().request("break_list"); r && r->value("ok", false))
                machine.breakpoints = r->value("breakpoints", nlohmann::json::array());
            if (auto r = link().request("snapshot_list"); r && r->value("ok", false))
                machine.snapshots = r->value("snapshots", nlohmann::json::array());
        }
        if (session.empty()) return;
        std::ifstream f(observatoryRoot() / "bus" / session / "events.jsonl");
        if (!f) return;
        f.seekg(eventsOffset);
        std::string line;
        while (std::getline(f, line)) {
            if (f.eof()) break; // a partial last line is read next time
            eventsOffset = f.tellg();
            auto j = nlohmann::json::parse(line, nullptr, false);
            if (!j.is_object()) continue;
            std::string kind = j.value("kind", "");
            latest[kind] = j;
            auto &v = byKind[kind];
            v.push_back(j);
            if (v.size() > 3000) v.erase(v.begin());
            log.push_back(j);
            if (log.size() > 1000) log.erase(log.begin());
        }
    }

}
