"""Read and point shader 0 texture slots in a loose, uncompressed .zdr drawable.

Reuses VISE's stream-prop resource readers (rsc8, zdr, drawable_write). The drawable
must be the loose RSC8 file stream-prop writes (not an `.rpf` packed file or a `.#dr`).
"""

from __future__ import annotations

import pathlib
import struct
import sys

_STREAM_PROP = pathlib.Path(__file__).resolve().parent.parent / "stream-prop"
if str(_STREAM_PROP) not in sys.path:
    sys.path.insert(0, str(_STREAM_PROP))
import drawable_write as dw  # noqa: E402
import rsc8  # noqa: E402
import zdr  # noqa: E402

# Shader texture parameter name hashes seen on stock GTA VI donor prop shaders.
KNOWN_SLOTS = {
    0xC8E8C282: "DiffuseTex",
    0xC6F46E79: "SpecularTex",
    0x1E77BF4C: "BumpTex",
}
SLOT_HASHES = {name.lower(): param for param, name in KNOWN_SLOTS.items()}


def resolve_slot(name: str) -> int:
    key = name.strip().lower()
    if key in SLOT_HASHES:
        return SLOT_HASHES[key]
    try:
        value = int(name, 0)
    except ValueError as exc:
        known = ", ".join(KNOWN_SLOTS.values())
        raise ValueError(f"unknown texture slot '{name}' (use one of {known}, or a 0x parameter hash)") from exc
    if not 0 < value <= 0xFFFFFFFF:
        raise ValueError(f"bad texture slot hash '{name}'")
    return value


def _shader0_records(data: bytes):
    magic, _version, sys_flags, _gfx_flags = struct.unpack_from("<4I", data, 0)
    if magic != rsc8.MAGIC:
        raise ValueError("not a loose RSC8 .zdr drawable")
    sys_size = sys_flags & rsc8.SYSTEM_SIZE_MASK
    resource = zdr.Resource(data[rsc8.HEADER_SIZE:], sys_size)
    drawable = zdr.Drawable(resource)
    shaders = resource.sp(drawable.group + 16) if drawable.group is not None else None
    if shaders is None:
        raise ValueError("drawable has no shader list")
    shader0 = resource.sp(shaders)
    if shader0 is None:
        raise ValueError("drawable has no shader 0")
    return resource, dw.texture_records(resource, shader0)


def read_slots(data: bytes) -> list[dict]:
    """Filled texture slots of shader 0: param hash, name, 64-bit pool key and 32-bit name hash."""
    resource, recs = _shader0_records(data)
    out = []
    for param, asset in recs.items():
        if asset is None:
            continue
        out.append({
            "param": param,
            "name": KNOWN_SLOTS.get(param, f"0x{param:08X}"),
            "key": zdr.u64(resource.sys, asset + 8),
            "name_hash": zdr.u32(resource.sys, asset - 8),
        })
    return out


def patch_slots(data: bytes, mapping: dict) -> bytes:
    """Point shader 0 slots at new pool textures. mapping: {param_hash: (key64, name_hash32)}."""
    resource, recs = _shader0_records(data)
    for param, (key, name_hash) in mapping.items():
        asset = recs.get(param)
        if asset is None:
            raise ValueError(f"shader 0 has no filled texture slot 0x{param:08X}")
        if zdr.u32(resource.sys, asset - 16) != 6 or zdr.u32(resource.sys, asset - 4) != 0:
            raise ValueError(f"slot 0x{param:08X}: unexpected texture asset header")
        # TextureReference: asset-8 is the 32-bit name hash (joaat), asset+8 the 64-bit pool key.
        struct.pack_into("<I", resource.sys, asset - 8, name_hash & 0xFFFFFFFF)
        struct.pack_into("<Q", resource.sys, asset + 8, key & 0xFFFFFFFFFFFFFFFF)
    return bytes(data[:rsc8.HEADER_SIZE]) + bytes(resource.sys) + bytes(resource.gfx)
