// leonida-wardrobe.asi: writes the exact list of items in the player's wardrobe to
// <VODKA>\mods\leonida\wardrobe_owned.txt for Leonida Studio. Read-only: it changes nothing
// in the game or the save.
//
// Why a plugin: VISE::_WARDROBE_SLOT_OF answers for items the player does not own (it borrows
// the slot of any owned item in the same category), so it cannot tell what is owned.
//
// The wardrobe walk is the one VISE core uses (core/src/native_items.cpp, MIT, GTA VI 1.0.2.1):
// LocalInventory() at image + 0x02EDE700, its wardrobe at +0x90, items at ext4 + 0x08, count at
// ext4 + 0x10; each item's info pointer at +0x38 holds the item hash at +0x08. The function's
// bytes are checked first, like VISE does, so another game build leaves the plugin idle.

#include <vise.hpp>
#include <vise_game.hpp>

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <Windows.h>

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <string>
#include <vector>

namespace {

constexpr std::uintptr_t kLocalInventoryRva = 0x02EDE700u;
constexpr std::uint8_t kInvBytesA[3] = {0x48, 0x8B, 0x05};
constexpr std::uint8_t kInvBytesB[9] = {0x48, 0x85, 0xC0, 0x74, 0x0B, 0x8B, 0x88, 0x9C, 0x00};
constexpr std::uint16_t kMaxItems = 4096u;

using LocalInventoryFn = void* (*)();

vise::Host g_host{nullptr};
vise_handle_t g_script{};
std::atomic<bool> g_stop{false};
std::uintptr_t g_base = 0u;
std::filesystem::path g_out;

bool bytes_match(std::uintptr_t base, std::size_t image_size, std::uintptr_t rva, const std::uint8_t* want,
                 std::size_t n) {
    if (base == 0u || rva + n > image_size) return false;
    return std::memcmp(reinterpret_cast<const void*>(base + rva), want, n) == 0;
}

// No C++ objects with destructors in here: it runs under __try.
int read_wardrobe_raw(std::uintptr_t base, std::uint32_t* out, int cap) {
    __try {
        void* inv = reinterpret_cast<LocalInventoryFn>(base + kLocalInventoryRva)();
        if (!inv) return -1;
        std::uint8_t* ext4 = nullptr;
        std::memcpy(&ext4, static_cast<std::uint8_t*>(inv) + 0x90u, 8u);
        if (!ext4) return -1;
        std::uint8_t** items = nullptr;
        std::uint16_t count = 0u;
        std::memcpy(&items, ext4 + 0x08u, 8u);
        std::memcpy(&count, ext4 + 0x10u, 2u);
        if (count > kMaxItems || (count != 0u && !items)) return -2;
        int n = 0;
        for (std::uint16_t i = 0u; i < count && n < cap; ++i) {
            std::uint8_t* item = items[i];
            if (!item) continue;
            const std::uint8_t* info = nullptr;
            std::memcpy(&info, item + 0x38u, 8u);
            if (!info) continue;
            std::uint32_t h = 0u;
            std::memcpy(&h, info + 0x08u, 4u);
            if (h) out[n++] = h;
        }
        return n;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return -3;
    }
}

bool write_atomic(const std::filesystem::path& path, const std::string& text) {
    std::error_code ec;
    std::filesystem::create_directories(path.parent_path(), ec);
    const std::filesystem::path part = path.wstring() + L".part";
    FILE* f = nullptr;
    if (_wfopen_s(&f, part.c_str(), L"wb") != 0) f = nullptr;
    if (!f) return false;
    const bool ok = std::fwrite(text.data(), 1, text.size(), f) == text.size();
    std::fclose(f);
    if (!ok) return false;
    return MoveFileExW(part.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH) != 0;
}

void VISE_CALL fiber(void*) {
    std::vector<std::uint32_t> buf(kMaxItems), last;
    int fails = 0;
    double since_write = 1e9;
    while (!g_stop.load(std::memory_order_relaxed)) {
        (void)g_host.script_wait(3000.0);
        since_write += 3.0;
        if (g_stop.load(std::memory_order_relaxed)) break;
        const vise::game::NativeInvoker inv(g_host);
        if (!inv.ready()) continue;
        const auto ped = vise::game::Player::local(inv).ped();
        if (!ped.valid() || !ped.exists()) continue;
        const int n = read_wardrobe_raw(g_base, buf.data(), static_cast<int>(buf.size()));
        if (n == -3) {
            if (++fails >= 3) {
                g_host.log(VISE_LOG_WARN, "[leonida-wardrobe] reading the wardrobe faulted 3 times; stopping");
                return;
            }
            continue;
        }
        if (n <= 0) continue;  // not loaded yet
        std::vector<std::uint32_t> now(buf.begin(), buf.begin() + n);
        std::sort(now.begin(), now.end());
        now.erase(std::unique(now.begin(), now.end()), now.end());
        if (now == last && since_write < 60.0) continue;
        std::string text;
        text.reserve(now.size() * 9u + 64u);
        char line[64];
        std::snprintf(line, sizeof(line), "# leonida-wardrobe v1 %lld %zu\n",
                      static_cast<long long>(std::time(nullptr)), now.size());
        text += line;
        for (const std::uint32_t h : now) {
            std::snprintf(line, sizeof(line), "%08X\n", h);
            text += line;
        }
        if (write_atomic(g_out, text)) {
            if (now != last) {
                std::snprintf(line, sizeof(line), "[leonida-wardrobe] %zu items in the wardrobe", now.size());
                g_host.log(VISE_LOG_INFO, line);
            }
            last.swap(now);
            since_write = 0.0;
        }
    }
}

std::filesystem::path module_dir() {
    HMODULE mod = nullptr;
    if (!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                            reinterpret_cast<LPCWSTR>(&module_dir), &mod) || !mod) {
        return std::filesystem::current_path();
    }
    wchar_t p[MAX_PATH * 4u]{};
    const DWORD len = GetModuleFileNameW(mod, p, static_cast<DWORD>(std::size(p)));
    if (len == 0u || len >= std::size(p)) return std::filesystem::current_path();
    return std::filesystem::path(p).parent_path();
}

}  // namespace

VISE_PLUGIN_ENTRY(const vise_host_api_v1* host, vise_plugin_info_v1* info) {
    try {
        const vise::Host api(host);
        if (const auto st = api.check(); st != VISE_OK) return st;
        if (g_host) return VISE_ERR_ALREADY_REGISTERED;
        if (!api.has_fibers()) return VISE_ERR_NOT_SUPPORTED;
        if (const auto st = vise::fill_info(info, "leonida-wardrobe", "1.0.0", "Leonida Studio"); st != VISE_OK)
            return st;

        vise_target_image_info_v1 image{};
        image.size = sizeof(image);
        if (api.target_image(&image) != VISE_OK || image.base_address == 0u) {
            api.log(VISE_LOG_WARN, "[leonida-wardrobe] no game image; idle");
            return VISE_OK;
        }
        const auto base = static_cast<std::uintptr_t>(image.base_address);
        const auto size = static_cast<std::size_t>(image.image_size);
        if (!bytes_match(base, size, kLocalInventoryRva, kInvBytesA, sizeof(kInvBytesA)) ||
            !bytes_match(base, size, kLocalInventoryRva + 7u, kInvBytesB, sizeof(kInvBytesB))) {
            api.log(VISE_LOG_WARN, "[leonida-wardrobe] this game build does not match 1.0.2.1; idle");
            return VISE_OK;
        }
        g_base = base;
        std::filesystem::path dir = module_dir();
        if (_wcsicmp(dir.filename().c_str(), L"plugins") == 0) dir = dir.parent_path();
        g_out = dir / L"mods" / L"leonida" / L"wardrobe_owned.txt";
        g_host = api;
        g_stop.store(false);
        if (const auto st = api.register_script(&fiber, nullptr, &g_script); st != VISE_OK) {
            g_host = vise::Host{nullptr};
            return st;
        }
        api.log(VISE_LOG_INFO, "[leonida-wardrobe] ready (read-only wardrobe list for Leonida Studio)");
        return VISE_OK;
    } catch (...) {
        g_host = vise::Host{nullptr};
        return VISE_ERR_INTERNAL;
    }
}

VISE_PLUGIN_SHUTDOWN(const vise_host_api_v1* host) {
    if (!g_host || host == nullptr) return;
    g_stop.store(true);
    try {
        (void)vise::Host(host).unregister_script(g_script);
    } catch (...) {
    }
    g_script = {};
    g_host = vise::Host{nullptr};
}
