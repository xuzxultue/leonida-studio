# `vise-textures.asi` — Runtime Texture-Add Plugin

`vise-textures.asi` is VISE's first-party runtime texture-add plugin for offline single-player GTA VI (`1.0.2.1`). It loads `.dgtex` texture files from `<runner>/mods/textures/` and answers the game's DirectStorage texture-pool reads from memory, so a cloned prop or weapon model can draw its own base colour, normal and specular textures without editing or repacking any game file. It is the companion runtime for [`scripts/stream-texture`](../../scripts/stream-texture/stream_texture.py); see [Custom textures](../../docs/custom-textures.md) for the full modder workflow.

## Folder layout

| File | Purpose |
| :--- | :--- |
| `plugins/vise-textures.asi` | The plugin (built from `plugins/vise-textures/`). |
| `mods/textures/**/*.dgtex` | Texture add/replace files (scanned recursively at start-up, sorted by path). |

No `.ini` is required. Delete the `.dgtex` files to undo; the plugin never writes to the game folder.

## What it does

- Reads each `.dgtex` (DGTX v2) file: action (`replace` or `add`), 64-bit key, 16-byte stock record template, alignment, pool path and tiled BC data.
- Reads each target stock `.ttpf` pool's directory (`ETPF` header, records, keys and chunk table) from disk and validates it (RDS5/ETPF magic, counts, sorted keys, chunk table end word).
- Plans, per pool, the new `ETPF` header/records/keys and a longer chunk table mapping the added/replaced data past the end of the stock pool. Replaced textures keep their index positions; added keys are appended in ascending order and must sort after the pool's last key.
- After the game opens the pool file through DirectStorage, serves the `ETPF` header, records and keys, extends the game's pool record to the longer chunk table, and serves reads of the new texture data from memory.
- Does nothing if there are no `.dgtex` files, if the host has no matched game image (offline hosts), or if the image is not GTA VI `1.0.2.1` with the expected size and COFF timestamp.
- Reads stock pools from the running executable's folder, or from a `game` directory next to the runner. It does not guess a hardcoded install path.

## Logs (`vise.log`)

Lines are prefixed with `[vise-textures]`:

```text
vise-textures 0.1.0 loaded (GTA VI 1.0.2.1 / VISE)
game folder: C:\Vidya\game
textures folder: C:\Vidya\vodka\mods\textures (1 .dgtex file(s))
data\ttdb\props\ttdb_props_1_3.ttpf:
  adding FFFAAF03D8994415 (texture 10843) from my_basecolor.dgtex: 45056 bytes at address 0x...
  pool ready: 0 replaced, 1 added, 45056 bytes of new data, chunk table 12 -> 15 words
applying 1 pool(s) of texture changes
watching DirectStorage from 14.2 s
swapped the chunk table of data\ttdb\props\ttdb_props_1_3.ttpf
served the keys of data\ttdb\props\ttdb_props_1_3.ttpf
read FFFAAF03D8994415: bytes 0-4096 of its data
unloaded cleanly
```

Common standby messages: `no matched game image from VISE; standby`, `standby: no .dgtex texture files in mods/textures`, `doing nothing: ...` (every file was skipped), `DirectStorage hook not active: ...` (the DirectStorage file/queue lookup failed; nothing was applied).

## How it works (zero static patching)

- **Build gate:** uses the VISE host `target_image` (ABI 1.2) for the image base, and checks build `1.0.2.1`, `SizeOfImage` `0x0B06D000` and COFF timestamp `0x6AF783D4`.
- **DirectStorage hooks:** resolves the game's DirectStorage factory from its import slot (`RVA 0x6793FB8`), creates a private queue through the factory, and replaces the factory's `OpenFile` vtable slot (4) and the queue `Enqueue` vtable slot (3) with the plugin's wrappers, restoring the originals on shutdown. The wrappers answer only reads belonging to planned pools and forward everything else to the originals.
- **Pool record swap:** when the game first reads a pool's `ETPF` header, the plugin finds the game's per-pool record (the `[file object][address-space size][...][chunk table pointer][u32 count]` block in private memory), confirms it by sampling the table words it already knows, and points it at an allocated extended table. Allocated tables are kept for the process lifetime because game threads may still read the previous/new table during a swap.
- **Serving:** for matching requests the plugin rewrites the DirectStorage request into an in-memory source (`MEMORY` option, zlib flag cleared, offset 0, source size = offered bytes) and enqueues it on the game's own queue.

## Configuration and coexistence

- **With `texswap.asi`:** both plugins hook the same DirectStorage factory/queue slots for the same `.dgtex` (DGTX v2) files. Do not run `texswap.asi` and `vise-textures.asi` together; remove `plugins/texswap.asi` and move any existing `.dgtex` files into `mods/textures/` to switch.
- **Windows only:** the plugin builds for Windows x64; the unit tests also build on Linux.

## Build and tests

The plugin is built with the rest of VISE (`VISE_BUILD_PLUGINS=ON`; option `VISE_BUILD_TEXTURES_PLUGIN`, default `ON` on Windows):

```powershell
cmake --build build --config Release --target vise_textures_asi
ctest --test-dir build -C Release -R textures --output-on-failure
```

- `vise.offline.textures_unit` (`tests/texture_tests.cpp`): `.dgtex` validation, pool planning for add/replace, key ordering, alignment gaps, duplicate-key resolution, case-insensitive pool grouping, and stock pool directory reading.
- `vise.offline.textures_plugin_smoke` (`tests/offline_smoke.cpp`): loads `vise-textures.asi` in the offline host and checks the standby, tick and clean-shutdown logs.
- `py -I scripts/test-stream-texture.py`: the Python tool (`scripts/stream-texture`).

## Limits

- GTA VI `1.0.2.1` only; the DirectStorage import RVA, vtable slots and request layout are build-specific.
- The in-game rendering pass is not covered by the offline tests; check `vise.log` for the lines above after installing texture files.
- Adding a texture changes a pool's index; replaced textures keep their index position. Only `.ttpf` pools opened through DirectStorage on the game's pool path are served.
- At most 32 data pieces per file (matching the DGTX header); each piece must be a multiple of 4 KiB.
