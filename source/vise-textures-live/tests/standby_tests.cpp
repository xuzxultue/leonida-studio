#include "runtime.hpp"

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <Windows.h>

#include <atomic>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <string>
#include <vector>

namespace {
std::atomic<int> factory_calls{0};
HRESULT factory(const GUID*, void**)
{
    ++factory_calls;
    return E_FAIL;
}
}

int main(int argc, char** argv)
{
    namespace fs = std::filesystem;
    if (argc != 2)
        return 1;
    const fs::path root = fs::path(argv[1]) / std::to_string(GetCurrentProcessId());
    const fs::path runner = root / "runner";
    const fs::path textures = runner / "mods" / "textures";
    fs::create_directories(textures);
    fs::create_directories(root / "game" / "data" / "ttdb");

    // Only the import page is committed. A stray game-image scan faults, while
    // a stray DS worker can be observed through the factory and import slot.
    constexpr std::size_t image_size = 0x0B06D000u;
    constexpr std::size_t import_rva = 0x6793FB8u;
    auto* image = static_cast<unsigned char*>(VirtualAlloc(nullptr, image_size, MEM_RESERVE, PAGE_NOACCESS));
    if (!image || !VirtualAlloc(image + (import_rva & ~std::size_t{4095}), 4096u, MEM_COMMIT, PAGE_READWRITE))
        return 1;
    auto** slot = reinterpret_cast<void**>(image + import_rva);
    *slot = reinterpret_cast<void*>(&factory);
    const vise_textures::TargetImage target{true, reinterpret_cast<std::uintptr_t>(image),
                                          image_size, 0x6AF783D4u, "1.0.2.1"};
    int failures = 0;
    for (int scenario = 0; scenario < 3; ++scenario) {
        if (scenario == 1) {
            std::ofstream invalid(textures / "broken.dgtex", std::ios::binary);
            invalid << "invalid texture";
        } else if (scenario == 2) {
            fs::remove(textures / "broken.dgtex");
            fs::remove(textures);
        }
        vise_textures::start(runner, target);
        Sleep(30);
        vise_textures::stop();
        vise_textures::stop();
        std::vector<std::string> logs;
        vise_textures::drain_logs(logs);
        bool standby = false;
        bool game_data = false;
        for (const auto& line : logs) {
            standby = standby || line.find(scenario == 1 ? "no texture files" : "standby: no .dgtex") != std::string::npos;
            game_data = game_data || line.find("game folder:") != std::string::npos;
        }
        if (!standby || (scenario != 1 && game_data) || factory_calls != 0 ||
            *slot != reinterpret_cast<void*>(&factory))
            ++failures;
    }
    VirtualFree(image, 0, MEM_RELEASE);
    fs::remove_all(root);
    if (failures != 0)
        std::fprintf(stderr, "texture standby: %d failures\n", failures);
    return failures == 0 ? 0 : 1;
}
