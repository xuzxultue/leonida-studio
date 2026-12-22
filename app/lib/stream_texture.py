#!/usr/bin/env python3
"""Build custom texture files (.dgtex) for the VISE runtime texture-add plugin (vise-textures.asi).

Workflow for a custom prop/weapon model built with scripts/stream-prop:
  1. Inspect the donor drawable's shader 0 texture slots:
       python scripts/stream-texture/stream_texture.py slots donor.zdr
  2. Turn your PNG into an added texture in the donor slot's own stock pool (its key and
     record template come from --template; the name is hashed and suffixed until its key
     sorts after the pool's last key and fits the pool's shard):
       python scripts/stream-texture/stream_texture.py add \
         --pool "<game>/data/ttdb/props/ttdb_props_1_3.ttpf" --template <stock key> \
         --png base.png --name my_basecolor --out "<runner>/mods/textures/my_basecolor.dgtex"
  3. Point the cloned model's shader 0 slot at the new texture name:
       python scripts/stream-texture/stream_texture.py slot "<runner>/mods/stream/addon/my_prop.zdr" \
         --slot DiffuseTex --texture my_basecolor
  4. Start the game through VISE; vise-textures.asi applies every .dgtex in mods/textures.

No game file is modified. `list` and `slots` need Python only; `add`/`replace` need
Pillow and (for BC7) NumPy (py -m pip install pillow numpy).
"""

from __future__ import annotations

import argparse
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import dgtex  # noqa: E402
import ttpf  # noqa: E402
import zdr_slots  # noqa: E402


def _load_pool(pool_path: str) -> dict:
    try:
        return ttpf.read_pool_directory(pathlib.Path(pool_path))
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc


def _template_key(pool: dict, value: str) -> int:
    text = value.strip()
    is_hex = text.lower().startswith("0x") or (
        len(text) == 16 and all(c in "0123456789abcdefABCDEF" for c in text)
    )
    key = int(text, 16) if is_hex else dgtex.mm3_64(text)
    if key not in pool["index_of"]:
        raise SystemExit(
            f"template texture 0x{key:016X} ('{text}') is not in this pool; "
            "run 'list' to find a stock texture key"
        )
    return key


def _texture_plan(args, pool: dict, record: bytes) -> dict:
    info = ttpf.descriptor_fields(record)
    fmt = info["format"]
    mips = info["mips"]
    mode = info["mode"]
    tile = ttpf.tile_for_mode(mode)
    png = pathlib.Path(args.png)
    if not png.is_file():
        raise SystemExit(f"PNG not found: {png}")
    try:
        w, h, used_mips, used_fmt, raw, layout = ttpf.encode_png(
            png, fmt, mips, tile, size=(info["width"], info["height"]),
            normal_map=bool(getattr(args, "normal_map", False)),
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    pieces = ttpf.template_pieces(pool, record, len(raw)) or ttpf.level_pieces(layout)
    if len(pieces) > 32 or sum(pieces) != len(raw):
        raise SystemExit("could not split the texture data into at most 32 pieces for .dgtex")
    return {
        "width": w, "height": h, "mips": used_mips, "format": used_fmt, "mode": mode,
        "tile": tile, "raw": raw, "pieces": pieces,
    }


def _pool_rel(args, pool_path: str) -> str:
    try:
        return dgtex.pool_rel_from_path(pathlib.Path(pool_path), getattr(args, "pool_rel", None))
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc


def cmd_list(args: argparse.Namespace) -> int:
    pool = _load_pool(args.pool)
    print(f"{pool['count']} texture(s) in {pool['path']} (virtual size {pool['virtual_size']:#x})")
    shown = 0
    for idx, key in enumerate(pool["keys"]):
        if args.limit is not None and shown >= args.limit:
            break
        info = ttpf.descriptor_fields(pool["records"][idx])
        base = f"{info['base']:#x}" if info["base"] is not None else "-"
        print(
            f"{idx:5d} {key:016X} {ttpf.format_name(info['format']):<14} "
            f"{info['width']}x{info['height']} mips {info['mips']} mode {info['mode']} base {base}"
        )
        shown += 1
    return 0


def cmd_add(args: argparse.Namespace) -> int:
    pool = _load_pool(args.pool)
    pool_rel = _pool_rel(args, args.pool)
    template_key = _template_key(pool, args.template)
    record = pool["records"][pool["index_of"][template_key]]
    spec = _texture_plan(args, pool, record)
    base_name = args.name.strip()
    if not base_name or not base_name.isascii():
        raise SystemExit("--name must be a non-empty ASCII texture name")
    try:
        name, key, name_hash = dgtex.allocate_add_name(base_name, pool, pool_rel)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if name != base_name:
        print(f"note: key for '{base_name}' would not sort after the pool (or breaks its shard); using '{name}'")
    out = pathlib.Path(args.out)
    dgtex.write_dgtex(
        out, action=dgtex.ADD, key=key, record=record, align=spec["tile"], pool_rel=pool_rel,
        data=spec["raw"], pieces=spec["pieces"],
    )
    print(
        f"added texture '{name}' (key 0x{key:016X}, nameHash 0x{name_hash:08X}) "
        f"{spec['width']}x{spec['height']} {ttpf.format_name(spec['format'])} "
        f"mips {spec['mips']} mode {spec['mode']}"
    )
    print(f"wrote {out}: {len(spec['raw'])} bytes, {len(spec['pieces'])} piece(s), "
          f"template 0x{template_key:016X} in {pool_rel}")
    print(f"point a cloned model slot at it: stream_texture.py slot <model.zdr> --slot DiffuseTex --texture {name}")
    return 0


def cmd_replace(args: argparse.Namespace) -> int:
    pool = _load_pool(args.pool)
    pool_rel = _pool_rel(args, args.pool)
    if args.key is not None and args.name is not None:
        raise SystemExit("pass only one of --key or --name")
    if args.key is None and args.name is None:
        raise SystemExit("pass --key <hex> or --name <stock texture name>")
    if args.key is not None:
        try:
            key = int(args.key.strip(), 16)
        except ValueError as exc:
            raise SystemExit("--key must be a hex texture key") from exc
        text = args.key.strip()
    else:
        text = args.name.strip()
        key = dgtex.mm3_64(text)
    if key not in pool["index_of"]:
        raise SystemExit(f"texture 0x{key:016X} ('{text}') is not in this pool; use 'add' for a new texture")
    record = pool["records"][pool["index_of"][key]]
    spec = _texture_plan(args, pool, record)
    out = pathlib.Path(args.out)
    dgtex.write_dgtex(
        out, action=dgtex.REPLACE, key=key, record=record, align=spec["tile"], pool_rel=pool_rel,
        data=spec["raw"], pieces=spec["pieces"],
    )
    print(
        f"replacing texture 0x{key:016X} {spec['width']}x{spec['height']} {ttpf.format_name(spec['format'])} "
        f"mips {spec['mips']} mode {spec['mode']}"
    )
    print(f"wrote {out}: {len(spec['raw'])} bytes, {len(spec['pieces'])} piece(s), in {pool_rel}")
    return 0


def cmd_find(args: argparse.Namespace) -> int:
    game = pathlib.Path(args.game)
    text = args.key.strip()
    is_hex = text.lower().startswith("0x") or (
        len(text) == 16 and all(c in "0123456789abcdefABCDEF" for c in text)
    )
    key = int(text, 16) if is_hex else dgtex.mm3_64(text)
    root = game / "data" / "ttdb"
    if not root.is_dir():
        raise SystemExit(f"no data\\ttdb folder under {game}")
    found = 0
    for pool_path in sorted(root.rglob("*.ttpf")):
        try:
            pool = ttpf.read_pool_directory(pool_path)
        except (OSError, ValueError):
            continue
        idx = pool["index_of"].get(key)
        if idx is None:
            continue
        info = ttpf.descriptor_fields(pool["records"][idx])
        rel = pool_path.relative_to(game).as_posix().replace("/", "\\")
        print(
            f"{rel}: index {idx} {ttpf.format_name(info['format'])} "
            f"{info['width']}x{info['height']} mips {info['mips']} mode {info['mode']}"
        )
        found += 1
    if not found:
        raise SystemExit(f"texture key 0x{key:016X} was not found in any .ttpf pool under {root}")
    return 0


def cmd_slots(args: argparse.Namespace) -> int:
    path = pathlib.Path(args.zdr)
    if not path.is_file():
        raise SystemExit(f"drawable not found: {path}")
    try:
        slots = zdr_slots.read_slots(path.read_bytes())
    except (OSError, ValueError, IndexError) as exc:
        raise SystemExit(f"{path}: {exc}") from exc
    print(f"shader 0 texture slots in {path}:")
    if not slots:
        print("  (no filled texture slots)")
    for slot in slots:
        print(
            f"  {slot['name']:<12} param 0x{slot['param']:08X} key 0x{slot['key']:016X} "
            f"nameHash 0x{slot['name_hash']:08X}"
        )
    return 0


def cmd_slot(args: argparse.Namespace) -> int:
    source = pathlib.Path(args.zdr)
    if not source.is_file():
        raise SystemExit(f"drawable not found: {source}")
    try:
        param = zdr_slots.resolve_slot(args.slot)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    texture = args.texture.strip()
    if not texture or not texture.isascii():
        raise SystemExit("--texture must be a non-empty ASCII texture name")
    key = dgtex.mm3_64(texture)
    name_hash = dgtex.joaat(texture)
    try:
        patched = zdr_slots.patch_slots(source.read_bytes(), {param: (key, name_hash)})
    except (ValueError, IndexError) as exc:
        raise SystemExit(f"{source}: {exc}") from exc
    out = pathlib.Path(args.out) if args.out else source
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(patched)
    print(
        f"set {zdr_slots.KNOWN_SLOTS.get(param, f'0x{param:08X}')} -> texture '{texture}' "
        f"(key 0x{key:016X}, nameHash 0x{name_hash:08X}) in {out}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="list the stock textures in a .ttpf pool")
    p_list.add_argument("--pool", required=True, help="stock .ttpf pool path")
    p_list.add_argument("--limit", type=int, default=None, help="only print the first N textures")
    p_list.set_defaults(func=cmd_list)

    def add_encode_args(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--pool", required=True, help="stock .ttpf pool path the donor slot's texture lives in")
        parser.add_argument("--png", required=True, help="PNG image (resized to the template's width/height)")
        parser.add_argument("--out", required=True, help="output .dgtex file (put it in <runner>/mods/textures)")
        parser.add_argument("--pool-rel", default=None, help="override the game-relative pool path stored in the .dgtex")
        parser.add_argument("--normal-map", action="store_true", help="renormalize BC5/BC7 normal maps while making mips")

    p_add = sub.add_parser("add", help="add a new texture to a stock pool (new name/key + record template)")
    add_encode_args(p_add)
    p_add.add_argument("--name", required=True, help="texture asset name to hash (may gain a _N suffix)")
    p_add.add_argument("--template", required=True, help="stock texture key (hex) or asset name used as record template")
    p_add.set_defaults(func=cmd_add)

    p_rep = sub.add_parser("replace", help="replace an existing stock pool texture's pixels everywhere")
    add_encode_args(p_rep)
    group = p_rep.add_mutually_exclusive_group(required=True)
    group.add_argument("--key", help="stock texture key to replace (hex)")
    group.add_argument("--name", help="stock texture asset name to replace")
    p_rep.set_defaults(func=cmd_replace)

    p_find = sub.add_parser("find", help="find which stock .ttpf pool holds a texture key or asset name")
    p_find.add_argument("--game", required=True, help="GTA VI game folder containing data\\ttdb")
    p_find.add_argument("--key", required=True, help="texture key (hex) or texture asset name")
    p_find.set_defaults(func=cmd_find)

    p_slots = sub.add_parser("slots", help="list shader 0 texture slots of a loose .zdr drawable")
    p_slots.add_argument("zdr", help="loose .zdr file (e.g. a donor or stream-prop output)")
    p_slots.set_defaults(func=cmd_slots)

    p_slot = sub.add_parser("slot", help="point one shader 0 texture slot of a loose .zdr at a texture name")
    p_slot.add_argument("zdr", help="loose .zdr file to edit")
    p_slot.add_argument("--slot", required=True, help="slot name (DiffuseTex, SpecularTex, BumpTex) or 0x parameter hash")
    p_slot.add_argument("--texture", required=True, help="texture asset name (hashed into key and name hash)")
    p_slot.add_argument("--out", default=None, help="write to this file instead of editing in place")
    p_slot.set_defaults(func=cmd_slot)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
