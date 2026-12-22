"""Write DGTX v2 texture files (.dgtex) read by vise-textures.asi.

A .dgtex file is a 512-byte header plus the texture's tiled BC payload. Its action is
either Replace (change the bytes of an existing pool texture) or Add (append a new
texture to a stock pool; the key must sort after the pool's last key and, for sharded
pools such as ttdb_props_1_3.ttpf, satisfy key & shard_n == shard_i).
"""

from __future__ import annotations

import pathlib
import re
import struct
import sys

# Texture names are hashed with VISE's stream-prop rhash (same hashes as the game).
_STREAM_PROP = pathlib.Path(__file__).resolve().parent.parent / "stream-prop"
if str(_STREAM_PROP) not in sys.path:
    sys.path.insert(0, str(_STREAM_PROP))
import rhash  # noqa: E402

HEAD_BYTES = 512
VERSION = 2
REPLACE = 1
ADD = 2


def mm3_64(name: str) -> int:
    return rhash.mm3_64(name)


def joaat(name: str) -> int:
    return rhash.joaat(name)


def valid_pool_rel(rel: str) -> bool:
    """Same relative-path rules the plugin enforces before it joins a pool onto the game folder."""
    if not rel or len(rel) > 300 or not rel.isascii():
        return False
    if rel[0] in "\\/" or rel[-1] in "\\/":
        return False
    start = 0
    for i, ch in enumerate(rel + "\\"):
        if ch in "\\/":
            part = rel[start:i]
            if not part or part == "..":
                return False
            start = i + 1
            continue
        code = ord(ch)
        if code < 0x20 or code >= 0x7F or ch == ":":
            return False
    return True


def pool_rel_from_path(pool_path: pathlib.Path, override: str | None = None) -> str:
    """Relative game path of a stock pool, e.g. data\\ttdb\\props\\ttdb_props_1_3.ttpf."""
    if override:
        rel = override.replace("/", "\\").strip("\\")
    else:
        raw_parts = [p for p in re.split(r"[\\/]+", str(pool_path)) if p]
        candidates = (raw_parts, list(pathlib.Path(pool_path).resolve().parts))
        rel = ""
        for parts in candidates:
            for i in range(len(parts) - 1):
                if parts[i].lower() == "data" and parts[i + 1].lower() == "ttdb":
                    rel = "\\".join(parts[i:])
                    break
            if rel:
                break
        if not rel:
            raise ValueError(
                f"{pool_path}: cannot tell the game-relative pool path; pass --pool-rel "
                "e.g. data\\ttdb\\props\\ttdb_props_1_3.ttpf"
            )
    if not valid_pool_rel(rel):
        raise ValueError(f"bad pool path '{rel}'")
    return rel


def shard_of(pool_rel: str) -> tuple[int, int] | None:
    """(index, count) for sharded pools named *_<index>_<count>.ttpf, else None."""
    leaf = pool_rel.replace("\\", "/").rsplit("/", 1)[-1]
    match = re.search(r"_(\d+)_(\d+)\.[^.]+$", leaf)
    return (int(match.group(1)), int(match.group(2))) if match else None


def allocate_add_name(base_name: str, pool: dict, pool_rel: str) -> tuple[str, int, int]:
    """Pick the first name (base, base_1, ...) whose key sorts after the pool and fits its shard."""
    taken = set(pool["keys"])
    last_key = pool["keys"][-1]
    shard = shard_of(pool_rel)
    suffix = 0
    while suffix < 1_000_000:
        name = base_name if suffix == 0 else f"{base_name}_{suffix}"
        key = mm3_64(name)
        if key > last_key and key not in taken and (shard is None or (key & shard[1]) == shard[0]):
            return name, key, joaat(name)
        suffix += 1
    raise ValueError(f"could not find a free key for '{base_name}' that sorts after this pool")


def write_dgtex(path: pathlib.Path, *, action: int, key: int, record: bytes, align: int,
                pool_rel: str, data: bytes, pieces: list[int]) -> None:
    """Write a DGTX v2 file. `record` is the 16-byte stock template record."""
    if not 0 <= key <= 0xFFFFFFFFFFFFFFFF:
        raise ValueError("key must fit in 64 bits")
    if action not in (REPLACE, ADD):
        raise ValueError("unknown action")
    if align not in (4096, 65536):
        raise ValueError("alignment must be 4096 or 65536")
    if len(record) != 16 or len(data) % 4096 != 0 or not (1 <= len(pieces) <= 32):
        raise ValueError("bad .dgtex inputs")
    if sum(pieces) != len(data) or any(piece <= 0 or piece % 4096 for piece in pieces):
        raise ValueError("pieces must be 4 KiB multiples summing to the texture data")
    rel_text = pool_rel.replace("/", "\\")
    if not valid_pool_rel(rel_text):
        raise ValueError("bad pool path for .dgtex")
    rel = rel_text.encode("ascii")
    rec = bytearray(record)
    address_word = struct.unpack_from("<I", rec, 8)[0] & ~0x1FFFFF
    struct.pack_into("<I", rec, 8, address_word)
    head = bytearray(HEAD_BYTES)
    head[0:4] = b"DGTX"
    struct.pack_into("<IIIQ", head, 4, VERSION, action, align, key)
    head[24:40] = rec
    struct.pack_into("<II", head, 40, len(data), len(pieces))
    struct.pack_into(f"<{len(pieces)}I", head, 48, *pieces)
    struct.pack_into("<H", head, 176, len(rel))
    head[178:178 + len(rel)] = rel
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(head) + data)


def read_dgtex(path: pathlib.Path) -> dict:
    """Parse a .dgtex file back (used by tests and diagnostics)."""
    raw = pathlib.Path(path).read_bytes()
    if len(raw) < HEAD_BYTES or raw[:4] != b"DGTX":
        raise ValueError("not a .dgtex file")
    version, action, align, key = struct.unpack_from("<IIIQ", raw, 4)
    if version != VERSION:
        raise ValueError(f"unsupported .dgtex version {version}")
    if action not in (REPLACE, ADD):
        raise ValueError(f"unknown texture action {action}")
    if align not in (4096, 65536):
        raise ValueError(f"bad texture alignment {align}")
    record = raw[24:40]
    size, piece_count = struct.unpack_from("<II", raw, 40)
    pool_len = struct.unpack_from("<H", raw, 176)[0]
    if piece_count == 0 or piece_count > 32 or pool_len == 0 or pool_len > 300:
        raise ValueError("damaged header")
    if 48 + piece_count * 4 > 176 or 178 + pool_len > HEAD_BYTES:
        raise ValueError("damaged header")
    pieces = list(struct.unpack_from(f"<{piece_count}I", raw, 48))
    if any(piece == 0 or piece % 4096 for piece in pieces):
        raise ValueError("a data piece is not a whole number of 4 KiB pages")
    try:
        pool_rel = raw[178:178 + pool_len].decode("ascii")
    except UnicodeDecodeError as exc:
        raise ValueError("pool path is not ASCII") from exc
    if not valid_pool_rel(pool_rel):
        raise ValueError(f"bad pool path '{pool_rel}'")
    data = raw[HEAD_BYTES:]
    if len(data) != size or sum(pieces) != size:
        raise ValueError("damaged .dgtex data")
    return {
        "action": action, "align": align, "key": key, "record": record,
        "pieces": pieces, "pool_rel": pool_rel, "data": data,
    }
