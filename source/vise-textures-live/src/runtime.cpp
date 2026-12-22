#include "runtime.hpp"

#include "planner.hpp"
#include "pool_io.hpp"

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <Windows.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdarg>
#include <cstdio>
#include <cstring>
#include <deque>
#include <filesystem>
#include <fstream>
#include <limits>
#include <memory>
#include <mutex>
#include <thread>
#include <vector>

namespace vise_textures {

namespace {

// ---- GTA VI 1.0.2.1 DirectStorage layout --------------------------------------------------------
constexpr DWORD kExpectedImageSize = 0x0B06D000u;    // 184,995,840 bytes
constexpr DWORD kExpectedTimestamp = 0x6AF783D4u;    // COFF TimeDateStamp
constexpr std::uintptr_t kGetFactoryIatRva = 0x6793FB8;  // game import slot for DStorageGetFactory
constexpr GUID kFactoryIid = {0x62959D11, 0xD45F, 0x4884, {0xA0, 0xA3, 0xF7, 0x86, 0x2E, 0xA2, 0x43, 0xAE}};
constexpr int kOpenFileSlot = 4;
constexpr int kCreateQueueSlot = 10;
constexpr int kEnqueueSlot = 3;
constexpr std::uint64_t kZlibFlag = 1;
constexpr std::uint64_t kMemorySourceFlag = 1ull << 22;
constexpr std::uint64_t kMaxDgtexBytes = 3ull << 30;  // Leonida Studio: 3 GiB (was 1 GiB)
constexpr std::size_t kMaxPathChars = 1024;

// ---- log queue (drained on the VISE tick thread) -----------------------------------------------
std::mutex g_log_mx;
std::deque<std::string> g_log_lines;
constexpr std::size_t kMaxQueuedLogs = 4096;

ULONGLONG g_t0 = 0;

double secs() { return static_cast<double>(GetTickCount64() - g_t0) / 1000.0; }

std::string format(const char* fmt, ...) {
    char buf[1024];
    va_list ap;
    va_start(ap, fmt);
    std::vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    return buf;
}

void log_line(std::string line) {
    try {
        std::lock_guard<std::mutex> lock(g_log_mx);
        if (g_log_lines.size() < kMaxQueuedLogs) {
            g_log_lines.push_back(std::move(line));
        }
    } catch (...) {
    }
}

std::string narrow(const std::wstring& w) {
    std::string s;
    s.reserve(w.size());
    for (const wchar_t c : w) {
        s.push_back(c < 128 ? static_cast<char>(c) : '?');
    }
    return s;
}

std::wstring widen_ascii(const std::string& s) {
    std::wstring w;
    w.reserve(s.size());
    for (const char c : s) {
        w.push_back(static_cast<wchar_t>(static_cast<unsigned char>(c)));
    }
    return w;
}

// ---- pool state -----------------------------------------------------------------------------------
struct PoolState {
    PoolPlan plan;
    std::atomic<const void*> file_object{nullptr};
    std::atomic<bool> swapped{false};
    std::atomic<ULONGLONG> keys_served{0};
    std::atomic<int> reads{0};
};

std::vector<std::unique_ptr<PoolState>> g_pools;
std::uintptr_t g_game = 0;
std::atomic<bool> g_stop{false};
std::thread g_thread;

// ---- live reload (Leonida Studio) -------------------------------------------------------------
// A .dgtex that was loaded at start-up and is later rewritten with the same key and size is copied
// into the served region, so the game gets the new pixels the next time it reads that texture.
struct LiveFile {
    std::filesystem::path path;
    std::filesystem::file_time_type mtime{};
    std::uintmax_t size{};
};
std::vector<LiveFile> g_live_files;
std::atomic<std::uint64_t> g_live_key{0};
std::atomic<bool> g_live_reported{true};

bool read_small_file(const std::filesystem::path& path, std::vector<std::uint8_t>& out);

void live_check() {
    namespace fs = std::filesystem;
    for (LiveFile& lf : g_live_files) {
        std::error_code ec;
        const auto mt = fs::last_write_time(lf.path, ec);
        if (ec) {
            continue;
        }
        const auto sz = fs::file_size(lf.path, ec);
        if (ec || (mt == lf.mtime && sz == lf.size)) {
            continue;
        }
        std::vector<std::uint8_t> bytes;
        if (!read_small_file(lf.path, bytes)) {
            continue;  // still being written: try again on the next tick
        }
        DgtexItem item;
        const std::string name = narrow(lf.path.filename().wstring());
        if (!parse_dgtex(bytes, name, item).empty()) {
            continue;  // half-written or invalid: keep the old pixels and try again
        }
        lf.mtime = mt;
        lf.size = sz;
        bool done = false;
        for (auto& pool : g_pools) {
            PoolPlan& plan = pool->plan;
            if (lower_ascii(plan.rel) != lower_ascii(item.pool_rel)) {
                continue;
            }
            for (const PoolPlan::Span& span : plan.spans) {
                if (span.key != item.key) {
                    continue;
                }
                done = true;
                if (item.data.size() != span.size || span.at + span.size > plan.region.size()) {
                    log_line("live: " + name + " changed size; restart the game to use it");
                    break;
                }
                std::memcpy(plan.region.data() + static_cast<std::size_t>(span.at), item.data.data(), item.data.size());
                g_live_key.store(item.key, std::memory_order_release);
                g_live_reported.store(false, std::memory_order_release);
                log_line(format("live: updated %016llX from %s; the game shows it the next time it loads this texture",
                                static_cast<unsigned long long>(item.key), name.c_str()));
                break;
            }
        }
        if (!done) {
            log_line("live: " + name + " is not one of the textures planned at start; restart the game to add it");
        }
    }
}

bool readable_ptr(const void* p, std::size_t n, bool exec) {
    if (p == nullptr || n == 0u) {
        return false;
    }
    const auto begin = reinterpret_cast<std::uintptr_t>(p);
    if (begin > std::numeric_limits<std::uintptr_t>::max() - n) {
        return false;
    }
    MEMORY_BASIC_INFORMATION mbi{};
    if (VirtualQuery(p, &mbi, sizeof(mbi)) == 0 || mbi.State != MEM_COMMIT ||
        (mbi.Protect & (PAGE_GUARD | PAGE_NOACCESS)) != 0u) {
        return false;
    }
    if (exec && (mbi.Protect & (PAGE_EXECUTE | PAGE_EXECUTE_READ | PAGE_EXECUTE_READWRITE | PAGE_EXECUTE_WRITECOPY)) == 0u) {
        return false;
    }
    const auto region = reinterpret_cast<std::uintptr_t>(mbi.BaseAddress);
    if (mbi.RegionSize > std::numeric_limits<std::uintptr_t>::max() - region) {
        return false;
    }
    return begin >= region && begin + n <= region + mbi.RegionSize;
}

bool safe_copy(void* dst, const void* src, std::size_t n) {
    __try {
        std::memcpy(dst, src, n);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

std::uint64_t word_at(const void* p) {
    std::uint64_t v = 0;
    safe_copy(&v, p, sizeof(v));
    return v;
}

// ---- DirectStorage hooks --------------------------------------------------------------------------
struct DsRequest {
    std::uint64_t options;
    void* destination;
    std::uint64_t page_offset;
    std::uint32_t destination_size;
    std::uint32_t pad0;
    const void* source;
    std::uint64_t offset;
    std::uint32_t source_size;
    std::uint32_t intermediate_size;
    std::uint64_t tag;
    const char* name;
};
static_assert(sizeof(DsRequest) == 0x48, "DirectStorage request layout");

struct DsQueueDesc {
    std::uint64_t source_type;
    std::uint16_t capacity;
    std::int8_t priority;
    const char* name;
    std::uint64_t unknown;
};

using GetFactoryFn = HRESULT (*)(const GUID*, void**);
using OpenFileFn = HRESULT (*)(void*, const wchar_t*, const GUID*, void**);
using CreateQueueFn = HRESULT (*)(void*, const DsQueueDesc*, const GUID*, void**);
using EnqueueFn = void (*)(void*, const DsRequest*);

std::atomic<OpenFileFn> g_open_file{nullptr};
std::atomic<EnqueueFn> g_enqueue{nullptr};
void** g_open_file_slot = nullptr;
void** g_enqueue_slot = nullptr;
std::mutex g_swap_mx;

void swap_tables();

bool ends_with(const wchar_t* path, const std::string& tail_ascii) {
    if (path == nullptr) {
        return false;
    }
    const std::wstring tail = widen_ascii(tail_ascii);
    const std::size_t n = std::wcslen(path);
    const std::size_t m = tail.size();
    if (n <= m || path[n - m - 1] != L'\\') {
        return false;
    }
    return _wcsicmp(path + n - m, tail.c_str()) == 0;
}

bool seh_copy_wpath(wchar_t* dst, std::size_t cap, const wchar_t* src) {
    __try {
        if (dst == nullptr || cap < 2u || src == nullptr) {
            return false;
        }
        for (std::size_t i = 0; i + 1u < cap; ++i) {
            const wchar_t c = src[i];
            dst[i] = c;
            if (c == L'\0') {
                return true;
            }
        }
        return false;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool seh_read_obj(void** dst, void** src) {
    __try {
        if (dst == nullptr || src == nullptr) {
            return false;
        }
        *dst = *src;
        return *dst != nullptr;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool seh_copy_request(DsRequest* dst, const DsRequest* src) {
    __try {
        if (dst == nullptr || src == nullptr) {
            return false;
        }
        *dst = *src;
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

HRESULT seh_call_open_file(OpenFileFn fn, void* factory, const wchar_t* path, const GUID* iid, void** obj) {
    __try {
        if (fn == nullptr) {
            return E_FAIL;
        }
        return fn(factory, path, iid, obj);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return E_FAIL;
    }
}

bool seh_call_enqueue(EnqueueFn fn, void* queue, const DsRequest* req) {
    __try {
        if (fn == nullptr || req == nullptr) {
            return false;
        }
        fn(queue, req);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

struct SwapCommit {
    volatile std::uint64_t* table_slot;
    std::uint64_t new_table;
    volatile std::uint32_t* count_slot;
    std::uint32_t new_count;
    volatile std::uint64_t* virtual_slot;
    std::uint64_t old_virtual;
    std::uint64_t new_virtual;
    bool update_virtual;
};

bool seh_commit_swap(const SwapCommit* w) {
    __try {
        if (w == nullptr || w->table_slot == nullptr || w->count_slot == nullptr) {
            return false;
        }
        InterlockedExchange64(reinterpret_cast<volatile LONG64*>(w->table_slot), static_cast<LONG64>(w->new_table));
        InterlockedExchange(reinterpret_cast<volatile LONG*>(w->count_slot), static_cast<LONG>(w->new_count));
        if (w->update_virtual && w->virtual_slot != nullptr) {
            InterlockedCompareExchange64(reinterpret_cast<volatile LONG64*>(w->virtual_slot),
                                         static_cast<LONG64>(w->new_virtual),
                                         static_cast<LONG64>(w->old_virtual));
        }
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

HRESULT ds_open_file(void* factory, const wchar_t* path, const GUID* iid, void** obj) noexcept {
    const HRESULT hr = seh_call_open_file(g_open_file.load(std::memory_order_acquire), factory, path, iid, obj);
    void* opened = nullptr;
    wchar_t copied[kMaxPathChars]{};
    if (FAILED(hr) || !seh_read_obj(&opened, obj) || !seh_copy_wpath(copied, kMaxPathChars, path)) {
        return hr;
    }
    try {
        for (auto& pool : g_pools) {
            const PoolPlan& plan = pool->plan;
            if (ends_with(copied, plan.rel) && (plan.in_pack || std::wcsstr(copied, L"\\pack\\") == nullptr)) {
                pool->file_object.store(opened, std::memory_order_release);
                log_line("the game opened " + narrow(copied));
                break;
            }
        }
    } catch (...) {
    }
    return hr;
}

void serve(void* queue, const DsRequest* r, const void* bytes, std::uint32_t size) {
    DsRequest mine = *r;
    mine.options = (r->options & ~kZlibFlag) | kMemorySourceFlag;
    mine.source = bytes;
    mine.offset = 0;
    mine.source_size = size;
    mine.intermediate_size = 0;
    seh_call_enqueue(g_enqueue.load(std::memory_order_acquire), queue, &mine);
}

void ds_enqueue(void* queue, const DsRequest* r) noexcept {
    const EnqueueFn original = g_enqueue.load(std::memory_order_acquire);
    DsRequest req{};
    if (!seh_copy_request(&req, r)) {
        seh_call_enqueue(original, queue, r);
        return;
    }
    bool served = false;
    try {
        if (req.source != nullptr && (req.options & kMemorySourceFlag) == 0u) {
            for (auto& pool : g_pools) {
                PoolState& p = *pool;
                if (req.source != p.file_object.load(std::memory_order_acquire)) {
                    continue;
                }
                const PoolPlan& plan = p.plan;
                const std::uint64_t n1 = plan.keys.size();
                if (n1 > std::numeric_limits<std::uint64_t>::max() / 16u ||
                    plan.etpf > std::numeric_limits<std::uint64_t>::max() - 16u) {
                    break;
                }
                const std::uint64_t records_bytes = n1 * 16u;
                const std::uint64_t keys_bytes = n1 * 8u;
                const std::uint64_t records_at = plan.etpf + 16u;
                if (records_bytes > std::numeric_limits<std::uint64_t>::max() - records_at) {
                    break;
                }
                const std::uint64_t keys_at = records_at + records_bytes;
                if (req.offset == plan.etpf && req.destination_size == 16u) {
                    // The game has its chunk table and is about to read the index: swap in the longer table now.
                    if (!p.swapped.load(std::memory_order_acquire)) {
                        std::lock_guard<std::mutex> lock(g_swap_mx);
                        if (!p.swapped.load(std::memory_order_relaxed)) {
                            swap_tables();
                        }
                    }
                    served = true;
                    serve(queue, &req, plan.header.data(), 16u);
                    break;
                }
                if (req.offset == records_at && records_bytes <= 0xFFFFFFFFu && req.destination_size == records_bytes &&
                    plan.records.size() >= static_cast<std::size_t>(records_bytes)) {
                    served = true;
                    serve(queue, &req, plan.records.data(), static_cast<std::uint32_t>(records_bytes));
                    log_line("served the texture records of " + plan.rel);
                    break;
                }
                if (req.offset == keys_at && keys_bytes <= 0xFFFFFFFFu && req.destination_size == keys_bytes &&
                    plan.keys.size() * sizeof(std::uint64_t) >= static_cast<std::size_t>(keys_bytes)) {
                    served = true;
                    serve(queue, &req, plan.keys.data(), static_cast<std::uint32_t>(keys_bytes));
                    p.keys_served.store(GetTickCount64(), std::memory_order_release);
                    log_line("served the keys of " + plan.rel);
                    break;
                }
                if (req.offset >= plan.file_size &&
                    plan.region.size() <= std::numeric_limits<std::uint64_t>::max() - plan.file_size &&
                    req.offset < plan.file_size + plan.region.size()) {
                    const std::uint64_t at = req.offset - plan.file_size;
                    if ((req.options & kZlibFlag) == 0u && req.source_size == req.destination_size &&
                        static_cast<std::uint64_t>(req.destination_size) <= plan.region.size() - at) {
                        if (p.reads.fetch_add(1) == 0) {
                            log_line("the game read new texture data from " + plan.rel);
                        }
                        static std::atomic<int> logged{0};
                        std::uint64_t key = 0;
                        std::uint64_t part = 0;
                        for (const PoolPlan::Span& span : plan.spans) {
                            if (at >= span.at && at < span.at + span.size) {
                                key = span.key;
                                part = at - span.at;
                                break;
                            }
                        }
                        if (key != 0 && key == g_live_key.load(std::memory_order_acquire) &&
                            !g_live_reported.exchange(true)) {
                            log_line(format("live: the game read %016llX again (%.1f s)", static_cast<unsigned long long>(key), secs()));
                        }
                        if (logged.fetch_add(1) < 64) {
                            log_line(format("read %016llX: bytes %llu-%llu of its data",
                                            static_cast<unsigned long long>(key),
                                            static_cast<unsigned long long>(part),
                                            static_cast<unsigned long long>(part + req.destination_size)));
                        }
                        served = true;
                        serve(queue, &req, plan.region.data() + static_cast<std::size_t>(at), req.destination_size);
                        break;
                    }
                    log_line(format("a read of new data this plugin cannot answer: %s offset 0x%llX, %u -> %u bytes, options 0x%llX",
                                    plan.rel.c_str(), static_cast<unsigned long long>(req.offset), req.source_size,
                                    req.destination_size, static_cast<unsigned long long>(req.options)));
                }
                break;
            }
        }
    } catch (...) {
    }
    if (!served) {
        seh_call_enqueue(original, queue, r);
    }
}

HRESULT seh_get_factory(GetFactoryFn fn, void** o) {
    __try {
        return fn(&kFactoryIid, o);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return E_FAIL;
    }
}

HRESULT seh_create_queue(CreateQueueFn fn, void* factory, const DsQueueDesc* desc, void** o) {
    __try {
        return fn(factory, desc, nullptr, o);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return E_FAIL;
    }
}

bool patch_slot(void** slot, void* fn) {
    DWORD prot = 0;
    if (VirtualProtect(slot, sizeof(void*), PAGE_READWRITE, &prot) == 0) {
        return false;
    }
    InterlockedExchangePointer(slot, fn);
    DWORD ignored = 0;
    VirtualProtect(slot, sizeof(void*), prot, &ignored);
    FlushInstructionCache(GetCurrentProcess(), slot, sizeof(void*));
    return true;
}

std::string install_ds_hooks() {
    auto* const iat = reinterpret_cast<void**>(g_game + kGetFactoryIatRva);
    if (!readable_ptr(iat, sizeof(void*), false)) {
        return "the game's DirectStorage import is not readable";
    }
    auto* const get_factory = reinterpret_cast<GetFactoryFn>(*iat);
    if (!readable_ptr(reinterpret_cast<void*>(get_factory), 1, true)) {
        return "DirectStorage is not set up yet";
    }
    void* factory = nullptr;
    if (FAILED(seh_get_factory(get_factory, &factory)) || !readable_ptr(factory, sizeof(void*), false)) {
        return "DirectStorage did not hand out its factory";
    }
    auto** const fm = *static_cast<void***>(factory);
    if (!readable_ptr(fm, sizeof(void*) * (kCreateQueueSlot + 1), false)) {
        return "DirectStorage's factory looks different";
    }
    const DsQueueDesc desc{0, 16, 0, "vise-textures", 1};
    void* queue = nullptr;
    auto* const create_queue = reinterpret_cast<CreateQueueFn>(fm[kCreateQueueSlot]);
    if (!readable_ptr(reinterpret_cast<void*>(create_queue), 1, true) ||
        FAILED(seh_create_queue(create_queue, factory, &desc, &queue)) ||
        !readable_ptr(queue, sizeof(void*), false)) {
        return "DirectStorage did not make a queue";
    }
    auto** const qm = *static_cast<void***>(queue);
    if (!readable_ptr(qm, sizeof(void*) * (kEnqueueSlot + 1), false) ||
        !readable_ptr(reinterpret_cast<void*>(qm[kEnqueueSlot]), 1, true) ||
        !readable_ptr(reinterpret_cast<void*>(fm[kOpenFileSlot]), 1, true)) {
        return "DirectStorage's queue looks different";
    }
    g_enqueue.store(reinterpret_cast<EnqueueFn>(qm[kEnqueueSlot]));
    g_open_file.store(reinterpret_cast<OpenFileFn>(fm[kOpenFileSlot]));
    if (!patch_slot(&fm[kOpenFileSlot], reinterpret_cast<void*>(&ds_open_file))) {
        return "cannot change DirectStorage's file method";
    }
    g_open_file_slot = &fm[kOpenFileSlot];
    if (!patch_slot(&qm[kEnqueueSlot], reinterpret_cast<void*>(&ds_enqueue))) {
        patch_slot(g_open_file_slot, reinterpret_cast<void*>(g_open_file.load()));
        g_open_file_slot = nullptr;
        return "cannot change DirectStorage's queue method";
    }
    g_enqueue_slot = &qm[kEnqueueSlot];
    return {};
}

void remove_ds_hooks() {
    if (g_enqueue_slot != nullptr && *g_enqueue_slot == reinterpret_cast<void*>(&ds_enqueue)) {
        patch_slot(g_enqueue_slot, reinterpret_cast<void*>(g_enqueue.load()));
    }
    if (g_open_file_slot != nullptr && *g_open_file_slot == reinterpret_cast<void*>(&ds_open_file)) {
        patch_slot(g_open_file_slot, reinterpret_cast<void*>(g_open_file.load()));
    }
    g_enqueue_slot = nullptr;
    g_open_file_slot = nullptr;
}

// ---- longer chunk tables --------------------------------------------------------------------------
bool swap_one(PoolState& pool, std::uint8_t* rec) {
    const PoolPlan& plan = pool.plan;
    const std::uint64_t table = word_at(rec + 32);
    const std::uint64_t count = word_at(rec + 40);
    if (plan.chunk_count < 3u || static_cast<std::uint32_t>(count) != plan.chunk_count ||
        plan.stock_chunks.size() < static_cast<std::size_t>(plan.chunk_count) ||
        static_cast<std::size_t>(plan.chunk_count) > (std::numeric_limits<std::size_t>::max() / 8u) ||
        !readable_ptr(reinterpret_cast<const void*>(table), static_cast<std::size_t>(plan.chunk_count) * 8u, false)) {
        return false;
    }
    for (const std::uint32_t k : {0u, 1u, plan.chunk_count / 2u, plan.chunk_count - 1u}) {
        if (word_at(reinterpret_cast<const std::uint8_t*>(table) + static_cast<std::size_t>(k) * 8u) != plan.stock_chunks[k]) {
            return false;
        }
    }
    const std::size_t words = plan.new_chunks.size();
    if (words == 0u || words > 8000000u || words > (std::numeric_limits<std::size_t>::max() / 8u)) {
        return false;
    }
    auto* const new_table = static_cast<std::uint64_t*>(VirtualAlloc(nullptr, words * 8u, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE));
    if (new_table == nullptr) {
        return false;
    }
    std::memcpy(new_table, plan.new_chunks.data(), words * 8u);
    SwapCommit commit{};
    commit.table_slot = reinterpret_cast<volatile std::uint64_t*>(rec + 32);
    commit.new_table = reinterpret_cast<std::uint64_t>(new_table);
    commit.count_slot = reinterpret_cast<volatile std::uint32_t*>(rec + 40);
    commit.new_count = static_cast<std::uint32_t>(words);
    commit.virtual_slot = reinterpret_cast<volatile std::uint64_t*>(rec + 8);
    commit.old_virtual = plan.virtual_size;
    commit.new_virtual = plan.new_virtual_size;
    commit.update_virtual = word_at(rec + 8) == plan.virtual_size;
    // Kept for the life of the process: game threads may still read the old or new table during a swap.
    // A failed commit is leaked on purpose, because a partial publish must stay readable.
    if (!seh_commit_swap(&commit)) {
        log_line("could not update the chunk table of " + plan.rel);
        return false;
    }
    log_line("swapped the chunk table of " + plan.rel);
    return true;
}

void swap_tables() {
    std::vector<PoolState*> want;
    for (auto& pool : g_pools) {
        if (!pool->swapped.load(std::memory_order_relaxed) && pool->file_object.load(std::memory_order_acquire) != nullptr) {
            want.push_back(pool.get());
        }
    }
    if (want.empty()) {
        return;
    }
    const ULONGLONG start = GetTickCount64();
    constexpr std::size_t kWindow = 1u << 20;
    static std::vector<std::uint8_t> buf(kWindow);
    std::uintptr_t cursor = 0x10000u;
    MEMORY_BASIC_INFORMATION mbi{};
    std::size_t left = want.size();
    while (left > 0 && !g_stop.load(std::memory_order_relaxed) &&
           VirtualQuery(reinterpret_cast<LPCVOID>(cursor), &mbi, sizeof(mbi)) != 0) {
        const auto base = reinterpret_cast<std::uintptr_t>(mbi.BaseAddress);
        const auto end = base + mbi.RegionSize;
        if (end <= cursor) {
            break;
        }
        cursor = end;
        if (mbi.State != MEM_COMMIT || mbi.Type != MEM_PRIVATE || (mbi.Protect & 0xFFu) != PAGE_READWRITE ||
            (mbi.Protect & (PAGE_GUARD | PAGE_WRITECOMBINE | PAGE_NOCACHE)) != 0u) {
            continue;
        }
        for (std::uintptr_t at = base; at < end && left > 0; at += kWindow) {
            const std::size_t n = std::min<std::size_t>(kWindow, static_cast<std::size_t>(end - at));
            if (reinterpret_cast<const std::uint8_t*>(at) == buf.data() ||
                !safe_copy(buf.data(), reinterpret_cast<const void*>(at), n)) {
                continue;
            }
            for (std::size_t i = 0; i + 48 <= n; i += 8u) {
                std::uint64_t v = 0;
                std::memcpy(&v, buf.data() + i, sizeof(v));
                for (PoolState* p : want) {
                    if (!p->swapped.load(std::memory_order_relaxed) &&
                        v == reinterpret_cast<std::uint64_t>(p->file_object.load(std::memory_order_acquire)) &&
                        swap_one(*p, reinterpret_cast<std::uint8_t*>(at + i))) {
                        p->swapped.store(true, std::memory_order_release);
                        --left;
                    }
                }
            }
        }
    }
    log_line(format("looked for %zu pool record(s) in %.1f s; %zu not found yet", want.size(),
                    static_cast<double>(GetTickCount64() - start) / 1000.0, left));
}

void worker() {
 try {
    SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_BELOW_NORMAL);
    std::string error = "not tried";
    for (int tries = 0; !g_stop.load(std::memory_order_relaxed) && tries < 120; ++tries) {
        error = install_ds_hooks();
        if (error.empty()) {
            break;
        }
        for (int i = 0; i < 10 && !g_stop.load(std::memory_order_relaxed); ++i) {
            std::this_thread::sleep_for(std::chrono::milliseconds(100));
        }
    }
    if (!error.empty()) {
        log_line("DirectStorage hook not active: " + error + "; texture files in mods/textures were not applied");
        return;
    }
    log_line(format("watching DirectStorage from %.1f s", secs()));
    int retries = 0;
    ULONGLONG last_report = GetTickCount64();
    while (!g_stop.load(std::memory_order_relaxed)) {
        std::this_thread::sleep_for(std::chrono::milliseconds(250));
        try {
            live_check();
        } catch (...) {
        }
        bool pending = false;
        for (auto& pool : g_pools) {
            const ULONGLONG served = pool->keys_served.load(std::memory_order_acquire);
            if (!pool->swapped.load(std::memory_order_acquire) && served != 0 && GetTickCount64() - served >= 1000u) {
                pending = true;
            }
        }
        if (pending && retries < 30) {
            ++retries;
            {
                std::lock_guard<std::mutex> lock(g_swap_mx);
                swap_tables();
            }
            for (int i = 0; i < 20 && !g_stop.load(std::memory_order_relaxed); ++i) {
                std::this_thread::sleep_for(std::chrono::milliseconds(100));
            }
        }
        if (GetTickCount64() - last_report >= 120000u) {
            last_report = GetTickCount64();
            std::string status = "status:";
            for (auto& pool : g_pools) {
                const PoolPlan& plan = pool->plan;
                status += format(" [%s: index %s, table %s, %d reads]", plan.rel.c_str(),
                                 pool->keys_served.load(std::memory_order_relaxed) != 0 ? "served" : "not read yet",
                                 pool->swapped.load(std::memory_order_relaxed) ? "swapped" : "NOT swapped",
                                 pool->reads.load(std::memory_order_relaxed));
            }
            log_line(status);
        }
    }
 } catch (...) {
    log_line("texture worker stopped after an internal error; texture files may be only partly applied");
 }
}

std::filesystem::path exe_dir() {
    wchar_t path[MAX_PATH * 4u]{};
    const DWORD len = GetModuleFileNameW(nullptr, path, static_cast<DWORD>(std::size(path)));
    if (len == 0u || len >= std::size(path)) {
        return {};
    }
    return std::filesystem::path(path).parent_path();
}

bool has_game_data(const std::filesystem::path& folder) {
    if (folder.empty()) {
        return false;
    }
    std::error_code ec;
    return std::filesystem::is_directory(folder / L"data" / L"ttdb", ec);
}

std::filesystem::path find_game_root(const std::filesystem::path& base_dir, std::uintptr_t game_base) {
    const std::filesystem::path from_exe = exe_dir();
    if (has_game_data(from_exe)) {
        return from_exe;
    }
    // Leonida Studio: runners such as VODKA host the game inside their own process, so also try
    // the game image's own file, the current directory and mods/textures/game-folder.txt.
    if (game_base != 0u) {
        wchar_t path[MAX_PATH * 4u]{};
        const DWORD len = GetModuleFileNameW(reinterpret_cast<HMODULE>(game_base), path, static_cast<DWORD>(std::size(path)));
        if (len != 0u && len < std::size(path)) {
            const std::filesystem::path dir = std::filesystem::path(path).parent_path();
            if (has_game_data(dir)) {
                return dir;
            }
        }
    }
    {
        std::error_code ec;
        const std::filesystem::path cwd = std::filesystem::current_path(ec);
        if (!ec && has_game_data(cwd)) {
            return cwd;
        }
    }
    {
        std::ifstream in(base_dir / L"mods" / L"textures" / L"game-folder.txt", std::ios::binary);
        std::string line;
        if (in && std::getline(in, line)) {
            while (!line.empty() && (line.back() == '\r' || line.back() == ' ' || line.back() == '\\' || line.back() == '/')) {
                line.pop_back();
            }
            if (line.size() >= 3u && static_cast<unsigned char>(line[0]) == 0xEFu) {
                line.erase(0, 3);  // UTF-8 BOM
            }
            const int n = MultiByteToWideChar(CP_UTF8, 0, line.data(), static_cast<int>(line.size()), nullptr, 0);
            if (n > 0) {
                std::wstring w(static_cast<std::size_t>(n), L'\0');
                MultiByteToWideChar(CP_UTF8, 0, line.data(), static_cast<int>(line.size()), w.data(), n);
                const std::filesystem::path listed(w);
                if (has_game_data(listed)) {
                    return listed;
                }
            }
        }
    }
    if (base_dir.has_parent_path()) {
        const std::filesystem::path sibling = base_dir.parent_path() / L"game";
        if (has_game_data(sibling)) {
            return sibling;
        }
    }
    return {};
}

bool read_small_file(const std::filesystem::path& path, std::vector<std::uint8_t>& out) {
    std::error_code ec;
    const auto size = std::filesystem::file_size(path, ec);
    if (ec || size == 0 || static_cast<std::uint64_t>(size) > kMaxDgtexBytes) {
        return false;
    }
    out.resize(static_cast<std::size_t>(size));
    std::ifstream in(path, std::ios::binary);
    if (!in) {
        return false;
    }
    in.read(reinterpret_cast<char*>(out.data()), static_cast<std::streamsize>(out.size()));
    return in && static_cast<std::size_t>(in.gcount()) == out.size();
}

std::vector<std::filesystem::path> find_dgtex(const std::filesystem::path& base_dir) {
    namespace fs = std::filesystem;
    const fs::path textures_dir = base_dir / L"mods" / L"textures";
    std::vector<fs::path> paths;
    std::error_code ec;
    if (fs::is_directory(textures_dir, ec)) {
        fs::recursive_directory_iterator it(textures_dir, fs::directory_options::skip_permission_denied, ec);
        const fs::recursive_directory_iterator end;
        for (; !ec && it != end && paths.size() < 4096u; it.increment(ec)) {
            std::error_code fec;
            if (!it->is_regular_file(fec)) {
                continue;
            }
            std::wstring ext = it->path().extension().wstring();
            for (wchar_t& c : ext) {
                if (c >= L'A' && c <= L'Z') {
                    c = static_cast<wchar_t>(c - L'A' + L'a');
                }
            }
            if (ext == L".dgtex") {
                paths.push_back(it->path());
            }
        }
    }
    std::sort(paths.begin(), paths.end());
    log_line("textures folder: " + narrow(textures_dir.wstring()) + " (" + std::to_string(paths.size()) + " .dgtex file(s))");
    if (paths.empty()) {
        log_line("standby: no .dgtex texture files in mods/textures (nothing hooked)");
    }
    return paths;
}

void stage_dgtex(const std::vector<std::filesystem::path>& paths, StockPoolReader& reader) {
    namespace fs = std::filesystem;
    std::vector<NamedDgtex> valid;
    valid.reserve(paths.size());
    std::uint64_t total_bytes = 0;
    for (const fs::path& path : paths) {
        std::error_code sec;
        const auto sz = fs::file_size(path, sec);
        if (sec || sz == 0 || static_cast<std::uint64_t>(sz) > kMaxDgtexBytes ||
            total_bytes > kMaxDgtexBytes - static_cast<std::uint64_t>(sz)) {
            log_line(narrow(path.filename().wstring()) + ": too large or the texture budget is full; skipped");
            continue;
        }
        std::vector<std::uint8_t> bytes;
        if (!read_small_file(path, bytes)) {
            log_line(narrow(path.filename().wstring()) + ": cannot read it; skipped");
            continue;
        }
        total_bytes += static_cast<std::uint64_t>(sz);
        {
            LiveFile lf;
            lf.path = path;
            std::error_code tec;
            lf.mtime = fs::last_write_time(path, tec);
            lf.size = static_cast<std::uintmax_t>(sz);
            g_live_files.push_back(std::move(lf));
        }
        NamedDgtex entry;
        entry.file = narrow(path.filename().wstring());
        const std::string why = parse_dgtex(bytes, entry.file, entry.item);
        if (!why.empty()) {
            log_line(entry.file + ": " + why + "; skipped");
            continue;
        }
        valid.push_back(std::move(entry));
    }

    std::vector<PoolPlan> plans;
    std::vector<std::string> plan_log;
    const std::string error = plan_all(valid, reader, plans, plan_log);
    for (std::string& line : plan_log) {
        log_line(std::move(line));
    }
    if (!error.empty()) {
        log_line("doing nothing: " + error);
        return;
    }
    g_pools.clear();
    g_pools.reserve(plans.size());
    for (PoolPlan& plan : plans) {
        auto state = std::make_unique<PoolState>();
        state->plan = std::move(plan);
        g_pools.push_back(std::move(state));
    }
    log_line("applying " + std::to_string(g_pools.size()) + " pool(s) of texture changes");
    g_stop.store(false, std::memory_order_release);
    g_thread = std::thread(worker);
}

}  // namespace

void start(const std::filesystem::path& base_dir, const TargetImage& target) {
    g_t0 = GetTickCount64();
    g_pools.clear();
    {
        std::lock_guard<std::mutex> lock(g_log_mx);
        g_log_lines.clear();
    }
    log_line(std::string("vise-textures 0.1.0+live loaded (GTA VI 1.0.2.1 / VISE, Leonida Studio live reload)"));
    if (!target.available) {
        log_line("no matched game image from VISE; standby (nothing hooked)");
        return;
    }
    // Empty installs never inspect game data, touch DirectStorage, or launch a worker.
    const auto paths = find_dgtex(base_dir);
    if (paths.empty()) {
        return;
    }
    if (target.build != "1.0.2.1" || target.image_size != kExpectedImageSize ||
        target.timestamp != kExpectedTimestamp || target.base == 0) {
        log_line("DirectStorage texture-add is only known for GTA VI 1.0.2.1; this image is build '" +
                 target.build + "'; standby (nothing hooked)");
        return;
    }
    g_game = target.base;
    const std::filesystem::path game_root = find_game_root(base_dir, target.base);
    if (!has_game_data(game_root)) {
        log_line("game folder was not found (beside the executable, the game image, the current folder or mods/textures/game-folder.txt); standby (nothing hooked)");
        return;
    }
    log_line("game folder: " + narrow(game_root.wstring()));
    StockPoolReader reader = [game_root](const std::string& rel, StockPool& out) {
        return read_stock_pool_file(game_root, rel, out);
    };
    stage_dgtex(paths, reader);
}

void stop() {
    g_stop.store(true, std::memory_order_release);
    try {
        if (g_thread.joinable()) {
            g_thread.join();
        }
    } catch (...) {
    }
    remove_ds_hooks();
    // Planned pools stay allocated for the process lifetime: a game thread may still be
    // inside a detour that read a vtable slot just before the hooks were restored.
}

void drain_logs(std::vector<std::string>& out) {
    std::lock_guard<std::mutex> lock(g_log_mx);
    constexpr std::size_t kMaxPerTick = 24;
    for (std::size_t i = 0; i < kMaxPerTick && !g_log_lines.empty(); ++i) {
        out.push_back(std::move(g_log_lines.front()));
        g_log_lines.pop_front();
    }
}

}  // namespace vise_textures
