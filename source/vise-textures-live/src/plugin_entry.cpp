#include "runtime.hpp"

#include <vise.hpp>

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <Windows.h>

#include <cstdint>
#include <filesystem>
#include <mutex>
#include <string>
#include <vector>

namespace {

const vise_host_api_v1* g_host = nullptr;
vise_handle_t g_tick{};

std::filesystem::path current_module_dir() {
    HMODULE mod = nullptr;
    if (GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                           reinterpret_cast<LPCWSTR>(&current_module_dir), &mod) == 0 ||
        mod == nullptr) {
        return std::filesystem::current_path();
    }
    wchar_t path_buf[MAX_PATH * 4u]{};
    const DWORD len = GetModuleFileNameW(mod, path_buf, static_cast<DWORD>(std::size(path_buf)));
    if (len == 0u || len >= std::size(path_buf)) {
        return std::filesystem::current_path();
    }
    return std::filesystem::path(path_buf).parent_path();
}

std::filesystem::path resolve_base_dir(const std::filesystem::path& plugin_dir) {
    const std::wstring leaf = plugin_dir.filename().wstring();
    if (leaf.size() == 7u && _wcsicmp(leaf.c_str(), L"plugins") == 0 && plugin_dir.has_parent_path()) {
        return plugin_dir.parent_path();
    }
    return plugin_dir;
}

void flush_logs(const vise_host_api_v1* host) {
    if (host == nullptr) {
        return;
    }
    std::vector<std::string> lines;
    vise_textures::drain_logs(lines);
    if (lines.empty()) {
        return;
    }
    const vise::Host api(host);
    for (const std::string& line : lines) {
        api.log(VISE_LOG_INFO, "[vise-textures] " + line);
    }
}

void VISE_CALL on_tick(void* /*user*/, double /*dt_seconds*/) {
    flush_logs(g_host);
}

}  // namespace

VISE_PLUGIN_ENTRY(const vise_host_api_v1* host, vise_plugin_info_v1* info) {
    const vise::Host api(host);
    if (const auto st = api.check(); st != VISE_OK) {
        return st;
    }
    if (g_host != nullptr) {
        return VISE_ERR_ALREADY_REGISTERED;
    }
    if (const auto st = vise::fill_info(info, "vise-textures", "0.1.0", "VISE"); st != VISE_OK) {
        return st;
    }
    if (const auto st = api.register_tick(&on_tick, nullptr, &g_tick); st != VISE_OK) {
        api.log(VISE_LOG_ERROR, "[vise-textures] could not register a tick; not loading");
        return st;
    }
    g_host = host;

    vise_textures::TargetImage target{};
    vise_target_image_info_v1 image{};
    image.size = sizeof(image);
    if (api.target_image(&image) == VISE_OK) {
        target.available = true;
        target.base = static_cast<std::uintptr_t>(image.base_address);
        target.image_size = image.image_size;
        target.timestamp = image.coff_timestamp;
        if (image.build.data != nullptr) {
            target.build = std::string(vise::view(image.build));
        }
    }

    try {
        const std::filesystem::path plugin_dir = current_module_dir();
        vise_textures::start(resolve_base_dir(plugin_dir), target);
    } catch (...) {
        api.log(VISE_LOG_WARN, "[vise-textures] texture setup failed; staying in standby");
    }
    return VISE_OK;
}

VISE_PLUGIN_SHUTDOWN(const vise_host_api_v1* host) {
    if (g_host == nullptr || host != g_host) {
        return;
    }
    try {
        vise_textures::stop();
        flush_logs(host);
        vise::Host(host).unregister_tick(g_tick);
        vise::Host(host).log(VISE_LOG_INFO, "[vise-textures] unloaded cleanly");
    } catch (...) {
    }
    g_tick = {};
    g_host = nullptr;
}
