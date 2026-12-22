#include "dgtex.hpp"
#include "planner.hpp"
#include "pool_io.hpp"

#include <array>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <map>
#include <string>
#include <vector>

namespace {

using namespace vise_textures;

int g_failures = 0;

void check(bool ok, const char* what) {
    if (!ok) {
        ++g_failures;
        std::fprintf(stderr, "FAIL: %s\n", what);
    }
}

void write_u16(std::uint8_t* p, std::uint16_t v) { std::memcpy(p, &v, sizeof(v)); }
void write_u32(std::uint8_t* p, std::uint32_t v) { std::memcpy(p, &v, sizeof(v)); }
void write_u64(std::uint8_t* p, std::uint64_t v) { std::memcpy(p, &v, sizeof(v)); }

std::uint32_t read_u32(const std::vector<std::uint8_t>& b, std::size_t at) {
    std::uint32_t v = 0;
    std::memcpy(&v, b.data() + at, sizeof(v));
    return v;
}

std::uint64_t chunk_word(std::uint64_t file_at, std::uint64_t virtual_at) {
    return (file_at / 256u) | ((virtual_at / 4096u) << 30u);
}

std::vector<std::uint8_t> make_item_bytes(DgtexItem item) {
    std::vector<std::uint8_t> b(512 + item.data.size(), 0);
    std::memcpy(b.data(), "DGTX", 4);
    write_u32(b.data() + 4, 2);
    write_u32(b.data() + 8, static_cast<std::uint32_t>(item.action));
    write_u32(b.data() + 12, item.align);
    write_u64(b.data() + 16, item.key);
    std::memcpy(b.data() + 24, item.record.data(), item.record.size());
    write_u32(b.data() + 40, static_cast<std::uint32_t>(item.data.size()));
    write_u32(b.data() + 44, static_cast<std::uint32_t>(item.pieces.size()));
    for (std::size_t i = 0; i < item.pieces.size(); ++i) {
        write_u32(b.data() + 48 + i * 4, item.pieces[i]);
    }
    std::memcpy(b.data() + 178, item.pool_rel.data(), item.pool_rel.size());
    write_u16(b.data() + 176, static_cast<std::uint16_t>(item.pool_rel.size()));
    std::memcpy(b.data() + 512, item.data.data(), item.data.size());
    return b;
}

DgtexItem make_item(DgtexAction action, std::uint64_t key, std::size_t data_bytes,
                    const std::string& name = "my_tex", std::uint32_t align = 4096) {
    DgtexItem item;
    item.action = action;
    item.align = align;
    item.key = key;
    for (std::size_t i = 0; i < 16; ++i) {
        item.record[i] = static_cast<std::uint8_t>(0x10 + i);
    }
    write_u32(item.record.data() + 8, 0x12345678u);
    item.data.assign(data_bytes, 0xAB);
    const std::size_t pieces = data_bytes / 4096u;
    item.pieces.assign(pieces, 4096u);
    item.pool_rel = "data\\ttdb\\props\\ttdb_assets_1_3.ttpf";
    item.file_name = name;
    return item;
}

StockPool make_stock(std::uint64_t virtual_size = 0x10000u, std::uint64_t file_size = 0x20000u) {
    StockPool stock;
    stock.file_size = file_size;
    stock.virtual_size = virtual_size;
    stock.etpf = 0x1000;
    stock.chunk_count = 3;
    stock.chunks = {0, 0, chunk_word(file_size, virtual_size)};
    stock.textures = 2;
    stock.record_bytes = 0x100;
    stock.header.fill(0);
    std::memcpy(stock.header.data(), "ETPF", 4);
    write_u32(stock.header.data() + 4, 634);
    write_u32(stock.header.data() + 8, 2);
    write_u32(stock.header.data() + 12, 0x100);
    stock.records.assign(2 * 16, 0x22);
    write_u32(stock.records.data() + 8, 0x00100000u);
    write_u32(stock.records.data() + 16 + 8, 0x00110000u);
    stock.keys = {0x1000u, 0x2000u};
    return stock;
}

void test_parse_valid_and_invalid() {
    const DgtexItem item = make_item(DgtexAction::Add, 0x1122334455667788ull, 8192);
    const auto bytes = make_item_bytes(item);
    DgtexItem parsed;
    check(parse_dgtex(bytes, "a.dgtex", parsed).empty(), "valid .dgtex parses");
    check(parsed.action == DgtexAction::Add && parsed.align == 4096u, "parsed action/align");
    check(parsed.key == 0x1122334455667788ull, "parsed key");
    check(parsed.pieces.size() == 2u && parsed.pieces[0] == 4096u, "parsed pieces");
    check(parsed.data.size() == 8192u && parsed.data[0] == 0xAB, "parsed data");
    check(parsed.pool_rel == "data\\ttdb\\props\\ttdb_assets_1_3.ttpf", "parsed pool path");
    check(parsed.record[8] == 0x78u, "parsed record");
    check(parsed.file_name == "a.dgtex", "parsed file name");

    auto bad = bytes;
    bad[0] = 'X';
    check(!parse_dgtex(bad, "x", parsed).empty(), "bad magic rejected");

    bad = bytes;
    write_u32(bad.data() + 4, 1);
    check(!parse_dgtex(bad, "x", parsed).empty(), "old version rejected");

    bad = bytes;
    write_u32(bad.data() + 8, 3);
    check(!parse_dgtex(bad, "x", parsed).empty(), "unknown action rejected");

    bad = bytes;
    write_u32(bad.data() + 12, 8192);
    check(!parse_dgtex(bad, "x", parsed).empty(), "bad alignment rejected");

    bad = bytes;
    write_u32(bad.data() + 48, 4096 + 512);
    check(!parse_dgtex(bad, "x", parsed).empty(), "piece not 4 KiB multiple rejected");

    bad = bytes;
    write_u32(bad.data() + 40, 4096);
    check(!parse_dgtex(bad, "x", parsed).empty(), "data size mismatch rejected");

    bad = bytes;
    bad.resize(bytes.size() - 1);
    check(!parse_dgtex(bad, "x", parsed).empty(), "truncated file rejected");

    bad = bytes;
    const std::string evil = "..\\..\\Windows\\system32\\x.ttpf";
    std::memcpy(bad.data() + 178, evil.data(), evil.size());
    write_u16(bad.data() + 176, static_cast<std::uint16_t>(evil.size()));
    check(!parse_dgtex(bad, "x", parsed).empty(), "pool path traversal rejected");

    bad = bytes;
    write_u16(bad.data() + 176, 0);
    check(!parse_dgtex(bad, "x", parsed).empty(), "empty pool path rejected");
}

void test_plan_pool_add() {
    const StockPool stock = make_stock();
    const DgtexItem item = make_item(DgtexAction::Add, 0x3000u, 8192);
    PoolPlan plan;
    std::vector<std::string> log;
    const std::string err = plan_pool(stock, item.pool_rel, false, {&item}, plan, log);
    check(err.empty(), "add plan succeeds");
    check(plan.added == 1u && plan.replaced == 0u && plan.textures == 3u, "add counts");
    check(plan.keys.size() == 3u && plan.keys.back() == 0x3000u, "added key appended");
    check(plan.records.size() == 3u * 16u, "records grew");
    const std::uint32_t addr = read_u32(plan.records, 2u * 16u + 8u);
    check((addr & 0x1FFFFFu) == 0x10u, "added record address points at new data");
    check((addr & ~0x1FFFFFu) == (0x12345678u & ~0x1FFFFFu), "high address bits kept");
    check(read_u32(std::vector<std::uint8_t>(plan.header.begin(), plan.header.end()), 8) == 3u,
          "header texture count updated");
    check(read_u32(std::vector<std::uint8_t>(plan.header.begin(), plan.header.end()), 12) == 0x100u + 256u,
          "header record bytes updated");
    check(plan.new_virtual_size == 0x12000u, "new virtual size");
    check(plan.region.size() == 0x2000u && plan.region[0] == 0xAB, "new data region");
    check(plan.spans.size() == 1u && plan.spans[0].at == 0u && plan.spans[0].size == 0x2000u &&
              plan.spans[0].key == 0x3000u,
          "span covers new data");
    check(plan.new_chunks.size() == 5u, "chunk table length");
    check(plan.new_chunks[2] == chunk_word(0x20000u, 0x10000u), "first new chunk maps start of data");
    check(plan.new_chunks[3] == chunk_word(0x21000u, 0x11000u), "second piece chunk");
    check((plan.new_chunks.back() & 0x3FFFFFFu) == (0x22000u / 256u) &&
              ((plan.new_chunks.back() >> 30u) & 0x3FFFFFu) == (0x12000u / 4096u),
          "sentinel word maps the extended end");
    bool saw_ready = false;
    for (const auto& line : log) {
        if (line.find("pool ready: 0 replaced, 1 added") != std::string::npos) {
            saw_ready = true;
        }
    }
    check(saw_ready, "pool ready log line");

    // Added keys must sort after the stock pool's last key.
    const DgtexItem low = make_item(DgtexAction::Add, 0x2000u, 4096);
    PoolPlan unused;
    log.clear();
    check(plan_pool(stock, low.pool_rel, false, {&low}, unused, log) == "nothing to do",
          "unsorted add key rejected");
    bool saw_skip = false;
    for (const auto& line : log) {
        if (line.find("does not sort after the pool's last key") != std::string::npos) {
            saw_skip = true;
        }
    }
    check(saw_skip, "unsorted add key logged");
}

void test_plan_pool_replace() {
    const StockPool stock = make_stock();
    std::vector<std::string> log;
    DgtexItem item = make_item(DgtexAction::Replace, 0x1000u, 4096, "rep.dgtex");
    // Matching first 8 bytes of the stock record avoids the shape mismatch note.
    for (std::size_t i = 0; i < 8; ++i) {
        item.record[i] = 0x22;
    }
    PoolPlan plan;
    check(plan_pool(stock, item.pool_rel, false, {&item}, plan, log).empty(), "replace plan succeeds");
    check(plan.replaced == 1u && plan.added == 0u && plan.textures == 2u, "replace counts");
    check(plan.keys == stock.keys, "replace keeps keys");
    check(read_u32(std::vector<std::uint8_t>(plan.header.begin(), plan.header.end()), 8) == 2u,
          "replace keeps texture count");
    const std::uint32_t addr = read_u32(plan.records, 8);
    check((addr & 0x1FFFFFu) == 0x10u, "replace points record at new data");
    check(plan.region.size() == 4096u, "replace data region");
    check(plan.new_chunks.size() == 4u, "replace chunk table length");

    DgtexItem missing = make_item(DgtexAction::Replace, 0x9999u, 4096);
    PoolPlan unused;
    check(plan_pool(stock, missing.pool_rel, false, {&missing}, unused, log) == "nothing to do",
          "unknown replace key rejected");
}

void test_plan_pool_alignment_gap() {
    const StockPool stock = make_stock(0x11000u, 0x21000u);
    const DgtexItem item = make_item(DgtexAction::Add, 0x3000u, 4096, "gap.dgtex", 65536);
    PoolPlan plan;
    std::vector<std::string> log;
    check(plan_pool(stock, item.pool_rel, false, {&item}, plan, log).empty(), "aligned add succeeds");
    check(plan.new_virtual_size == 0x21000u, "add aligned to 64 KiB boundary");
    check(plan.new_chunks.size() == 5u, "gap + piece + sentinel chunks");
    check(plan.new_chunks[2] == chunk_word(0x21000u, 0x11000u), "gap chunk maps start of gap");
    check(plan.new_chunks[3] == chunk_word(0x30000u, 0x20000u), "piece chunk starts at aligned address");
    check(plan.region.size() == 0x10000u, "region covers gap and data");
    check(plan.region[0] == 0u && plan.region[0xEFFFu] == 0u, "gap is zero filled");
    check(plan.region[0xF000u] == 0xAB, "data starts after gap");
    check(plan.spans.size() == 1u && plan.spans[0].at == 0xF000u, "span offset includes gap");
}

void test_plan_all_dedupe_and_grouping() {
    const StockPool stock = make_stock();
    std::vector<NamedDgtex> files;
    NamedDgtex a;
    a.file = "a.dgtex";
    a.item = make_item(DgtexAction::Add, 0x3000u, 4096, "a.dgtex");
    a.item.pool_rel = "data\\ttdb\\props\\same.ttpf";
    a.item.data.assign(4096u, 0x11);
    files.push_back(a);
    NamedDgtex b = a;
    b.file = "b.dgtex";
    b.item.data.assign(4096u, 0x22);
    files.push_back(b);

    std::map<std::string, int> reads;
    std::vector<PoolPlan> plans;
    std::vector<std::string> log;
    const StockPoolReader reader = [&](const std::string& rel, StockPool& out) {
        ++reads[lower_ascii(rel)];
        out = stock;
        return std::string();
    };
    check(plan_all(files, reader, plans, log).empty(), "plan_all succeeds with duplicate keys");
    check(plans.size() == 1u, "one pool planned");
    check(plans[0].added == 1u && plans[0].region.size() == 4096u && plans[0].region[0] == 0x22u,
          "later file name wins duplicate key");
    check(reads["data\\ttdb\\props\\same.ttpf"] == 1, "pool read once");
    bool saw_conflict = false;
    for (const auto& line : log) {
        if (line.find("both change") != std::string::npos && line.find("using b.dgtex") != std::string::npos) {
            saw_conflict = true;
        }
    }
    check(saw_conflict, "duplicate key logged");

    // Pool grouping is case-insensitive and keeps the first spelling.
    NamedDgtex c = a;
    c.file = "c.dgtex";
    c.item.key = 0x4000u;
    c.item.pool_rel = "DATA\\TTDB\\PROPS\\SAME.TTPF";
    files.clear();
    files.push_back(a);
    files.push_back(c);
    reads.clear();
    plans.clear();
    log.clear();
    check(plan_all(files, reader, plans, log).empty(), "case-insensitive pool grouping succeeds");
    check(plans.size() == 1u && plans[0].rel == "data\\ttdb\\props\\same.ttpf", "first pool spelling kept");
    check(plans[0].added == 2u, "both items planned into one pool");
    check(reads["data\\ttdb\\props\\same.ttpf"] == 1, "grouped pool read once");

    // Forward slashes are the same pool, and a pack/ prefix is remembered for the hook.
    NamedDgtex slash = a;
    slash.file = "slash.dgtex";
    slash.item.key = 0x5000u;
    slash.item.pool_rel = "data/ttdb/props/same.ttpf";
    NamedDgtex packed;
    packed.file = "packed.dgtex";
    packed.item = make_item(DgtexAction::Add, 0x3000u, 4096, "packed.dgtex");
    packed.item.pool_rel = "pack/data/foo.ttpf";
    files.clear();
    files.push_back(a);
    files.push_back(slash);
    files.push_back(packed);
    reads.clear();
    plans.clear();
    log.clear();
    check(plan_all(files, reader, plans, log).empty(), "slash and pack paths plan");
    check(plans.size() == 2u, "slash path shares the backslash pool");
    const PoolPlan* same = nullptr;
    const PoolPlan* pack = nullptr;
    for (const PoolPlan& planned : plans) {
        if (planned.rel == "data\\ttdb\\props\\same.ttpf") {
            same = &planned;
        }
        if (planned.rel == "pack\\data\\foo.ttpf") {
            pack = &planned;
        }
    }
    check(same != nullptr && same->added == 2u && same->rel.find('/') == std::string::npos, "slash path normalized");
    check(pack != nullptr && pack->in_pack, "pack/ prefix marked in_pack");

    // Both files using forward slashes (or a slash file followed by a backslash file)
    // still count as the same key. The later path wins.
    NamedDgtex slash_a = a;
    slash_a.file = "slash_a.dgtex";
    slash_a.item.pool_rel = "data/ttdb/props/same.ttpf";
    slash_a.item.data.assign(4096u, 0x31);
    NamedDgtex slash_b = slash_a;
    slash_b.file = "slash_b.dgtex";
    slash_b.item.data.assign(4096u, 0x32);
    NamedDgtex back = slash_a;
    back.file = "back.dgtex";
    back.item.pool_rel = "data\\ttdb\\props\\same.ttpf";
    back.item.data.assign(4096u, 0x33);
    files.clear();
    files.push_back(slash_a);
    files.push_back(slash_b);
    files.push_back(back);
    reads.clear();
    plans.clear();
    log.clear();
    check(plan_all(files, reader, plans, log).empty(), "forward-slash duplicates plan");
    check(plans.size() == 1u && plans[0].added == 1u && plans[0].region.size() == 4096u &&
              plans[0].region[0] == 0x33u,
          "later file wins when only the slashes differ");

    // A missing pool is reported and stops the plan.
    files.clear();
    files.push_back(a);
    std::vector<NamedDgtex> missing = files;
    missing[0].item.pool_rel = "data\\ttdb\\missing.ttpf";
    log.clear();
    const StockPoolReader failing = [](const std::string&, StockPool&) { return std::string("cannot open the pool"); };
    check(plan_all(missing, failing, plans, log) == "no pool could be changed", "reader failure reported");
    bool saw_unreadable = false;
    for (const auto& line : log) {
        if (line.find("cannot open the pool") != std::string::npos) {
            saw_unreadable = true;
        }
    }
    check(saw_unreadable, "reader failure logged");
}

void test_pool_io_roundtrip() {
    namespace fs = std::filesystem;
    const StockPool stock = make_stock();
    std::vector<std::uint8_t> file(static_cast<std::size_t>(stock.file_size), 0);
    std::memcpy(file.data(), "RDS5", 4);
    write_u32(file.data() + 4, stock.chunk_count);
    write_u64(file.data() + 8, stock.virtual_size);
    for (std::size_t i = 0; i < stock.chunks.size(); ++i) {
        write_u64(file.data() + 16 + i * 8, stock.chunks[i]);
    }
    const std::uint64_t etpf = (24u + (stock.chunk_count - 1u) * 8u + 255u) / 256u * 256u;
    std::memcpy(file.data() + etpf, "ETPF", 4);
    write_u32(file.data() + etpf + 4, 634);
    write_u32(file.data() + etpf + 8, stock.textures);
    write_u32(file.data() + etpf + 12, stock.record_bytes);
    std::memcpy(file.data() + etpf + 16, stock.records.data(), stock.records.size());
    std::memcpy(file.data() + etpf + 16 + stock.records.size(), stock.keys.data(), stock.keys.size() * 8u);

    const fs::path dir = fs::temp_directory_path() / "vise-textures-tests";
    std::error_code ec;
    fs::remove_all(dir, ec);
    fs::create_directories(dir / "data" / "ttdb" / "props", ec);
    const fs::path pool_path = dir / "data" / "ttdb" / "props" / "test.ttpf";
    {
        std::ofstream out(pool_path, std::ios::binary);
        out.write(reinterpret_cast<const char*>(file.data()), static_cast<std::streamsize>(file.size()));
    }
    StockPool loaded;
    const std::string err = read_stock_pool_file(dir, "data\\ttdb\\props\\test.ttpf", loaded);
    check(err.empty(), "stock pool file reads");
    check(loaded.file_size == stock.file_size && loaded.virtual_size == stock.virtual_size, "pool sizes read");
    check(loaded.chunk_count == stock.chunk_count && loaded.chunks == stock.chunks, "chunk table read");
    check(loaded.etpf == etpf && loaded.textures == stock.textures && loaded.record_bytes == stock.record_bytes,
          "ETPF directory read");
    check(loaded.keys == stock.keys && loaded.records == stock.records, "records and keys read");

    check(read_stock_pool_file(dir, "data\\ttdb\\props\\missing.ttpf", loaded) == "cannot open the pool",
          "missing pool reported");
    check(read_stock_pool_file(dir, "..\\..\\Windows\\system32\\x.ttpf", loaded) == "bad pool path",
          "pool path cannot escape the game folder");

    // Corrupt the second key's order so the reader rejects the pool.
    write_u64(file.data() + etpf + 16 + stock.records.size() + 8u, 0x900u);
    {
        std::ofstream out(pool_path, std::ios::binary | std::ios::trunc);
        out.write(reinterpret_cast<const char*>(file.data()), static_cast<std::streamsize>(file.size()));
    }
    check(read_stock_pool_file(dir, "data\\ttdb\\props\\test.ttpf", loaded) == "the pool's keys are not sorted",
          "unsorted pool keys rejected");

    fs::remove_all(dir, ec);
}

}  // namespace

int main() {
    test_parse_valid_and_invalid();
    test_plan_pool_add();
    test_plan_pool_replace();
    test_plan_pool_alignment_gap();
    test_plan_all_dedupe_and_grouping();
    test_pool_io_roundtrip();
    if (g_failures != 0) {
        std::fprintf(stderr, "%d check(s) failed\n", g_failures);
        return 1;
    }
    std::puts("vise_textures_tests PASS");
    return 0;
}
