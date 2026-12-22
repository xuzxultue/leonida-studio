"""Leonida Studio - live clothing decal editor for GTA VI (VODKA + VISE).

Runs a small web app on http://127.0.0.1:8765 . It reads the game's decal textures (read-only),
lets you design a replacement in the browser, and writes VISE .dgtex texture files.
Game files are never modified: output goes to the output folder, or (when you turn it on)
to <VODKA>/mods/textures/leonida-studio/ where vise-textures.asi loads it.
"""
from __future__ import annotations

import base64
import bisect
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP / "lib"))
import dgtex  # noqa: E402
import ttpf  # noqa: E402

import catalogue_builder  # noqa: E402

VERSION = "1.0.0"
ROOT = APP.parent


def _data_dir() -> Path:
    """Where your work, settings and the catalogue live. An installed copy keeps them in
    %LOCALAPPDATA%\\Leonida Studio; the developer folder keeps them next to the app."""
    if os.environ.get("LEONIDA_DATA"):
        return Path(os.environ["LEONIDA_DATA"])
    if not (APP / "installed.txt").exists() and (ROOT / "designs").is_dir() and (ROOT / "catalogue").is_dir():
        return ROOT
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Leonida Studio"


DATA = _data_dir()
DATA.mkdir(parents=True, exist_ok=True)
CAT = DATA / "catalogue"
CACHE = DATA / "cache"
CACHE.mkdir(exist_ok=True)
CONFIG = DATA / "config.json"
if not CONFIG.exists() and (APP / "config.json").exists():      # settings of older versions
    CONFIG.write_bytes((APP / "config.json").read_bytes())
DEFAULTS = {
    "game_dir": "",
    "vodka_dir": str(Path(os.environ.get("LOCALAPPDATA", "")) / "VODKA"),
    "install_to_vodka": False,
    "auto_refresh": True,
    "embroidery": True,
    "setup_done": False,
    "tour_done": False,
    "accepted_terms": False,
    "character": "jason",
    "check_updates": True,
}
PAYLOAD = APP / "payload"           # what Leonida Studio adds to VODKA (with your OK, in the setup)
REFRESH = PAYLOAD / "scripts" / "leonida_studio_refresh.luau"
WARDROBE_SCRIPT = ROOT / "vise-scripts" / "leonida_wardrobe.luau"
BC = {71: 1, 72: 1, 77: 3, 78: 3, 80: 4, 81: 4, 83: 5, 84: 5, 98: 7, 99: 7}
POOLS = {n: rf"data\ttdb\peds\decorations_{n}_3.ttpf" for n in range(4)}
# garment textures (stitched logos go into their bump maps)
POOLS.update({10 + n: rf"data\ttdb\peds\ttdb_peds_{n}_3.ttpf" for n in range(4)})
POOLS[14] = r"data\ttdb\peds\peds_loose.ttpf"
_pool_cache: dict[int, dict] = {}
_lock = threading.Lock()


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG.exists():
        try:
            cfg.update(json.loads(CONFIG.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def pool(n: int) -> dict:
    with _lock:
        if n not in _pool_cache:
            _pool_cache[n] = ttpf.read_pool_directory(Path(load_config()["game_dir"]) / POOLS[n])
        return _pool_cache[n]


DESIGNS = DATA / "designs"  # your own work: the picture of each applied print and its editable layers


def save_design(n: int, key: int, png: bytes, design) -> None:
    from io import BytesIO
    from PIL import Image
    DESIGNS.mkdir(exist_ok=True)
    (DESIGNS / "thumbs").mkdir(exist_ok=True)
    stem = f"d{n}_{key:016X}"
    (DESIGNS / f"{stem}.png").write_bytes(png)
    im = Image.open(BytesIO(png)).convert("RGBA")
    im.thumbnail((192, 192), Image.LANCZOS)
    im.save(DESIGNS / "thumbs" / f"{stem}.webp", "WEBP", quality=85)
    if design:
        part = DESIGNS / f"{stem}.leonida.json.part"
        part.write_text(json.dumps({"app": "leonida-studio", "version": 1, "pool": n, "key": f"{key:016X}",
                                    "saved_at": int(time.time()), **design}), encoding="utf-8")
        os.replace(part, DESIGNS / f"{stem}.leonida.json")


def designs_index() -> dict:
    """stem -> {thumb: mtime or None, layers: bool} for every print you have a design for."""
    out: dict = {}
    if not DESIGNS.exists():
        return out
    for f in DESIGNS.glob("thumbs/*.webp"):
        out.setdefault(f.stem, {"thumb": None, "layers": False})["thumb"] = int(f.stat().st_mtime)
    for f in DESIGNS.glob("*.leonida.json"):
        out.setdefault(f.name.split(".")[0], {"thumb": None, "layers": False})["layers"] = True
    return out


def out_dir(cfg: dict) -> Path:
    if cfg.get("install_to_vodka"):
        return Path(cfg["vodka_dir"]) / "mods" / "textures" / "leonida-studio"
    return DATA / "output"


# ---- reading a stock decal (full resolution) --------------------------------------------------

def _detile_level0(layout: ttpf.Layout, buf: bytes):
    lv = layout.levels[0]
    el = layout.element
    pat = (ttpf.PATTERNS_4K if layout.tile == 4096 else ttpf.PATTERNS_64K)[el.bit_length() - 1]
    tiles_across = lv.stored_across // layout.tile_across
    xparts = [ttpf._part(pat, x + lv.tile_x, True) for x in range(lv.across)]
    out = bytearray(lv.across * lv.down * el)
    dst = 0
    for y in range(lv.down):
        if lv.tail:
            ypart = ttpf._part(pat, y + lv.tile_y, False)
            for x in range(lv.across):
                at = xparts[x] | ypart
                out[dst:dst + el] = buf[at:at + el]
                dst += el
        else:
            row = (y // layout.tile_down) * tiles_across
            ypart = ttpf._part(pat, y, False)
            for x in range(lv.across):
                at = lv.offset + (row + x // layout.tile_across) * layout.tile + (xparts[x] | ypart)
                out[dst:dst + el] = buf[at:at + el]
                dst += el
    return bytes(out), lv.across * 4, lv.down * 4


def stock_raw_many(n: int, keys: list[int]) -> dict[int, bytes]:
    """The original tiled texture data (all mips, exactly as the game reads it) of several textures of
    pool n, unpacked in one bcunpack run."""
    p = pool(n)
    vas = [c["va"] for c in p["chunks"]]
    tmp = Path(tempfile.mkdtemp(dir=CACHE))
    jobs, plan = [], []
    for key in keys:
        d = ttpf.descriptor_fields(p["records"][p["index_of"][key]])
        lay = ttpf.Layout(d["width"], d["height"], d["mips"], d["format"], ttpf.tile_for_mode(d["mode"]))
        parts = []
        j = bisect.bisect_right(vas, d["base"]) - 1
        while j < len(p["chunks"]) and p["chunks"][j]["va"] < d["base"] + lay.size:
            c = p["chunks"][j]
            if c["va"] + c["size"] > d["base"]:
                f = tmp / f"{key:016X}_{j}.bin"
                jobs.append(f"{p['path']}\t{c['off']}\t{c['end'] - c['off']}\t{c['codec']}\t{BC[d['format']]}\t{c['size']}\t{f}")
                parts.append((c["va"], f))
            j += 1
        plan.append((key, d, lay, parts))
    subprocess.run([str(APP / "bin" / "bcunpack.exe")], input="\n".join(jobs), text=True, capture_output=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    out = {}
    for key, d, lay, parts in plan:
        buf = bytearray(lay.size)
        ok = True
        for va, f in parts:
            if not f.exists():
                ok = False
                continue
            data = f.read_bytes()
            a = va - d["base"]
            lo, hi = max(a, 0), min(a + len(data), lay.size)
            buf[lo:hi] = data[lo - a:hi - a]
            f.unlink()
        if ok:
            out[key] = bytes(buf)
    for f in tmp.glob("*"):
        f.unlink()
    tmp.rmdir()
    return out


def stock_png(n: int, key: int) -> Path:
    cache = CACHE / f"d{n}_{key:016X}.png"
    if cache.exists():
        return cache
    import texture2ddecoder as t2d
    from PIL import Image
    p = pool(n)
    d = ttpf.descriptor_fields(p["records"][p["index_of"][key]])
    lay = ttpf.Layout(d["width"], d["height"], d["mips"], d["format"], ttpf.tile_for_mode(d["mode"]))
    buf = stock_raw_many(n, [key])[key]
    blocks, w, h = _detile_level0(lay, buf)
    dec = {1: t2d.decode_bc1, 3: t2d.decode_bc3, 4: t2d.decode_bc4, 5: t2d.decode_bc5, 7: t2d.decode_bc7}[BC[d["format"]]]
    Image.frombytes("RGBA", (w, h), dec(blocks, w, h), "raw", "BGRA").crop((0, 0, d["width"], d["height"])).save(cache)
    return cache


# ---- embroidery bump maps -----------------------------------------------------------------------
# Many prints are embroidered: their decoration layer pairs the print with a normal map that has the
# original logo's stitches in it. A new design needs a matching one, or the old logo's bumps show.

_partners = None


def partners() -> dict:
    global _partners
    if _partners is None:
        f = CAT / "normal_partners.json"
        _partners = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    return _partners


def embroidery_normal(png: bytes, w: int, h: int) -> bytes:
    """A stitched-embroidery normal map (RG = x/y slope, 127 = flat) shaped like the design's coverage."""
    import io
    import numpy as np
    from PIL import Image, ImageFilter
    im = Image.open(io.BytesIO(png)).convert("RGBA").resize((w, h), Image.LANCZOS)
    cov = (np.asarray(im)[:, :, 3] > 127).astype(np.float32)
    k = max(w, h) / 1024.0
    puff = np.asarray(Image.fromarray((cov * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(12 * k)), np.float32) / 255 * cov
    yy, xx = np.mgrid[0:h, 0:w]
    stitch = (np.sin((xx * 0.5 + yy) * 2 * np.pi / (16.0 * k)) * 0.5 + 0.5) * cov
    hgt = Image.fromarray(((puff + stitch * 0.12) / 1.12 * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.5 * k))
    hgt = np.asarray(hgt, np.float32) / 255
    dx, dy = np.gradient(hgt, axis=1) * 5 / k, np.gradient(hgt, axis=0) * 5 / k
    n = np.dstack([-dx, -dy, np.ones_like(hgt)])
    n /= np.linalg.norm(n, axis=2, keepdims=True)
    rgb = ((n * 0.5 + 0.5) * 255).round().clip(0, 255).astype(np.uint8)
    rgb[..., 2] = 0
    buf = io.BytesIO()
    Image.fromarray(rgb, "RGB").save(buf, "PNG")
    return buf.getvalue()


def build_partner_normals(n: int, key: int, png: bytes, cfg: dict) -> list:
    out = []
    for pn, pk in partners().get(f"{key:016X}", []):
        k2 = int(pk, 16)
        p = pool(pn)
        d = ttpf.descriptor_fields(p["records"][p["index_of"][k2]])
        build_dgtex(pn, k2, embroidery_normal(png, d["width"], d["height"]), out_dir(cfg) / f"d{pn}_{pk}.dgtex")
        shared = [a for a, v in partners().items() if a != f"{key:016X}" and [pn, pk] in v]
        out.append({"pool": pn, "key": pk, "shared_with": len(shared)})
    return out


def remove_partner_normals(key: int, cfg: dict) -> list:
    """Give the game back the original stitch maps of a print, unless another of your prints uses them."""
    removed = []
    prep = prepared()
    mine = {f.stem.split("_", 1)[1] for f in out_dir(cfg).glob("d*_*.dgtex") if f.stem not in prep}
    for pn, pk in partners().get(f"{key:016X}", []):
        users = [a for a, v in partners().items() if [pn, pk] in v and a in mine and a != f"{key:016X}"]
        if not users and (out_dir(cfg) / f"d{pn}_{pk}.dgtex").exists():
            revert_to_stock(cfg, pn, int(pk, 16))
            removed.append(pk)
    return removed


# ---- prepared prints: exact copies of the originals, so later edits go in live ------------------
# The plugin decides at game start which textures it serves; a print it does not serve can only be
# added by restarting. A prepared print is served from the start with the game's own bytes (it looks
# exactly the same), so changing it later is a live update.

PREPARED = DESIGNS / "prepared.json"
_prep_lock = threading.Lock()
prep_job = {"running": False, "done": 0, "total": 0, "bytes": 0, "skipped": 0, "error": None, "finished_at": None}


def prepared() -> set:
    try:
        return set(json.loads(PREPARED.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return set()


def set_prepared(stems: set) -> None:
    DESIGNS.mkdir(exist_ok=True)
    part = PREPARED.with_suffix(".json.part")
    part.write_text(json.dumps(sorted(stems)), encoding="utf-8")
    os.replace(part, PREPARED)


def write_raw_dgtex(n: int, key: int, raw: bytes, dest: Path) -> None:
    p = pool(n)
    record = p["records"][p["index_of"][key]]
    d = ttpf.descriptor_fields(record)
    lay = ttpf.Layout(d["width"], d["height"], d["mips"], d["format"], ttpf.tile_for_mode(d["mode"]))
    if len(raw) != lay.size:
        raise ValueError(f"original data of {key:016X} has the wrong size")
    pieces = ttpf.template_pieces(p, record, len(raw)) or ttpf.level_pieces(lay)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(".dgtex.part")
    dgtex.write_dgtex(part, action=dgtex.REPLACE, key=key, record=record, align=ttpf.tile_for_mode(d["mode"]),
                      pool_rel=POOLS[n], data=raw, pieces=pieces)
    check = dgtex.read_dgtex(part)
    if check["key"] != key or check["data"] != raw:
        part.unlink(missing_ok=True)
        raise ValueError("the written file did not validate")
    os.replace(part, dest)


def revert_to_stock(cfg: dict, n: int, key: int) -> bool:
    """Put the original back in place of your design: live in a running game, and still prepared.
    If the original cannot be unpacked, the file is deleted instead (the game shows the original
    again after a restart)."""
    stem = f"d{n}_{key:016X}"
    dest = out_dir(cfg) / f"{stem}.dgtex"
    with _prep_lock:
        s = prepared()
        raw = stock_raw_many(n, [key]).get(key)
        if raw is None:
            dest.unlink(missing_ok=True)
            s.discard(stem)
        else:
            write_raw_dgtex(n, key, raw, dest)
            s.add(stem)
        set_prepared(s)
    return raw is not None


def mark_mine(stems) -> None:
    with _prep_lock:
        s = prepared()
        if s & set(stems):
            set_prepared(s - set(stems))


PREP_CAP = 1536 << 20  # the plugin takes 3 GiB at most; leave room for your own designs


def texture_bytes(n: int, key: int) -> int:
    p = pool(n)
    d = ttpf.descriptor_fields(p["records"][p["index_of"][key]])
    return ttpf.Layout(d["width"], d["height"], d["mips"], d["format"], ttpf.tile_for_mode(d["mode"])).size


def prep_todo(cfg: dict, prints: list) -> tuple[list, int, int]:
    """(prints still to prepare, their bytes, bytes already in mods/textures)."""
    want = {}
    for n, k in prints:
        want[(int(n), k.upper())] = 1
        for pn, pk in partners().get(k.upper(), []):
            want[(int(pn), pk.upper())] = 1
    d = out_dir(cfg)
    todo = [(n, k) for (n, k) in want if not (d / f"d{n}_{k}.dgtex").exists() and int(k, 16) in pool(n)["index_of"]]
    have = sum(f.stat().st_size for f in d.glob("*.dgtex")) if d.exists() else 0
    return todo, sum(texture_bytes(n, int(k, 16)) + 512 for n, k in todo), have


def prepare_prints(cfg: dict, prints: list) -> None:
    """Background job: prepared copies of these prints (and their stitch maps) that are not in place yet."""
    want = {}
    for n, k in prints:
        want[(int(n), k.upper())] = 1
        for pn, pk in partners().get(k.upper(), []):
            want[(int(pn), pk.upper())] = 1
    d = out_dir(cfg)
    todo = [(n, k) for (n, k) in want if not (d / f"d{n}_{k}.dgtex").exists()]
    prep_job.update(running=True, done=0, total=len(todo), bytes=0, skipped=0, error=None, finished_at=None)
    try:
        by_pool = {}
        for n, k in todo:
            by_pool.setdefault(n, []).append(int(k, 16))
        for n, keys in by_pool.items():
            p = pool(n)
            keys = [k for k in keys if k in p["index_of"]]
            for i in range(0, len(keys), 40):
                batch = keys[i:i + 40]
                raws = stock_raw_many(n, batch)
                with _prep_lock:
                    s = prepared()
                    for k in batch:
                        dest = d / f"d{n}_{k:016X}.dgtex"
                        if k in raws and not dest.exists():
                            write_raw_dgtex(n, k, raws[k], dest)
                            s.add(dest.stem)
                            prep_job["bytes"] += len(raws[k])
                        elif k not in raws:
                            prep_job["skipped"] += 1  # its original could not be unpacked
                        prep_job["done"] += 1
                    set_prepared(s)
    except Exception as e:  # noqa: BLE001
        prep_job["error"] = str(e)
    finally:
        prep_job.update(running=False, finished_at=int(time.time()))


def unprepare(cfg: dict) -> int:
    """Delete the prepared copies (not your designs). Best with the game closed."""
    with _prep_lock:
        s = prepared()
        n = 0
        for stem in s:
            f = out_dir(cfg) / f"{stem}.dgtex"
            if f.exists():
                f.unlink()
                n += 1
        set_prepared(set())
    return n


# ---- 3D models (exported from the game with openRAGE, read-only) -------------------------------

MODELS = "packs.rpf/packs/base/models"
_model_lock = threading.Lock()


_garments_cache: dict = {}


CHARACTERS = {"jason": {"name": "Jason", "g": 1, "files": ["jason_garments.json", "jason_garments_extra.json"]},
              "lucia": {"name": "Lucia", "g": 2, "files": ["lucia_garments.json"]}}


def who(cfg: dict | None = None, q: dict | None = None) -> str:
    w = ((q or {}).get("who") or (cfg or load_config()).get("character") or "jason").lower()
    return w if w in CHARACTERS else "jason"


def garments(w: str = "jason") -> list:
    """The character's garment models: their own story clothes plus every other clothing model made for them."""
    if w not in _garments_cache:
        g = []
        for name in CHARACTERS[w]["files"]:
            f = CAT / name
            if f.exists():
                g += json.loads(f.read_text(encoding="utf-8"))
        _garments_cache[w] = g
    return _garments_cache[w]


_item_models_cache = None


def item_models() -> dict:
    """Shop item hash -> its exact garment model(s), from the game's kit data (catalogue/item_models.json)."""
    global _item_models_cache
    if _item_models_cache is None:
        f = CAT / "item_models.json"
        exact = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        fa = CAT / "item_models_approx.json"   # a similar model, where the game data names none
        approx = json.loads(fa.read_text(encoding="utf-8")) if fa.exists() else {}
        approx = {h: m for h, m in approx.items() if h not in exact}
        _item_models_cache = {**approx, **exact, "_approx": sorted(approx)}
    return _item_models_cache


def model_allowed(archive: str, file: str) -> bool:
    allowed = {(g["archive"], g["file"]) for w in CHARACTERS for g in garments(w)}
    allowed |= {m for ms in MANNEQUIN.values() for m in ms}
    for h, ms in item_models().items():
        if h != "_approx":
            allowed.update((a, f) for a, f in ms)
    return (archive, file) in allowed


_render_sem = threading.BoundedSemaphore(3)
_render_locks: dict = {}
_render_locks_guard = threading.Lock()


def model_render(archive: str, file: str) -> Path:
    """A front three-quarter picture of a garment model (grey, transparent background), cropped square. Cached."""
    if not model_allowed(archive, file):
        raise ValueError("unknown model")
    import hashlib
    out = CACHE / "renders" / (hashlib.sha1(f"{archive}/{file}".encode()).hexdigest()[:16] + ".png")
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    with _render_locks_guard:
        lk = _render_locks.setdefault(out.name, threading.Lock())
    with lk, _render_sem:
        if out.exists():
            return out
        raw = out.with_suffix(".raw.png")
        subprocess.run([str(APP / "bin" / "openrage.exe"), "--game", load_config()["game_dir"], "model",
                        f"{MODELS}/{archive}/{file}", "--render", str(raw), "--yaw", "-80"], capture_output=True, text=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if not raw.exists():
            raise ValueError("render failed")
        from PIL import Image
        im = Image.open(raw).convert("RGBA")
        box = im.getchannel("A").getbbox()
        if box:
            im = im.crop(box)
        side = int(max(im.size) * 1.08) or 1
        sq = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        sq.paste(im, ((side - im.width) // 2, (side - im.height) // 2))
        sq.resize((384, 384), Image.LANCZOS).save(out)
        raw.unlink(missing_ok=True)
    return out


def render_path(archive: str, file: str) -> Path:
    if not model_allowed(archive, file):
        raise ValueError("unknown model")
    import hashlib
    return CACHE / "renders" / (hashlib.sha1(f"{archive}/{file}".encode()).hexdigest()[:16] + ".png")


_render_pending: dict = {}          # (archive, file) -> when asked; newest first, so what is on screen comes first
_render_cv = threading.Condition()
_render_workers = 0
RENDER_WORKERS = 2


def render_later(archive: str, file: str) -> None:
    """Queue a model picture; two background workers render them, most recently asked first."""
    global _render_workers
    key = (archive, file)
    with _render_cv:
        _render_pending[key] = time.monotonic()
        if len(_render_pending) > 400:   # pictures nobody looks at any more
            for k in sorted(_render_pending, key=_render_pending.get)[:len(_render_pending) - 400]:
                del _render_pending[k]
        if _render_workers < RENDER_WORKERS:
            _render_workers += 1
            threading.Thread(target=_render_worker, daemon=True).start()
        _render_cv.notify()


def _render_worker() -> None:
    global _render_workers
    while True:
        with _render_cv:
            if not _render_pending:
                _render_workers -= 1
                return
            key = max(_render_pending, key=_render_pending.get)
            del _render_pending[key]
        try:
            if not render_path(*key).exists():
                model_render(*key)
        except Exception:
            pass


def warm_renders(hashes: list) -> None:
    """Render the pictures of the given shop items in the background (owned items first)."""
    im = item_models()
    for h in hashes:
        for a, f in im.get(h, [])[:1]:
            try:
                model_render(a, f)
            except Exception:
                pass


def model_glb(archive: str, file: str) -> Path:
    if not model_allowed(archive, file):
        raise ValueError("unknown model")
    import hashlib
    out = CACHE / "models" / (hashlib.sha1(f"{archive}/{file}".encode()).hexdigest()[:16] + ".glb")
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    with _model_lock:
        r = subprocess.run([str(APP / "bin" / "openrage.exe"), "--game", load_config()["game_dir"], "model",
                            f"{MODELS}/{archive}/{file}", "-o", str(out)], capture_output=True, text=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if not out.exists():
        raise ValueError("export failed: " + (r.stderr or r.stdout)[-300:])
    return out


MANNEQUIN = {
    "jason": [
        ("metapeds_player.rpf", "player_story000_01_head_mr1_cau_000_m+hi.#dd"),
        ("metapeds_hand.rpf", "hand_mr1_000_nude_cull+hi.#dd"),
        ("metapeds_player.rpf", "player_story000_01_pantsjeans_mr1_002_regular_mw_long_full+hi.#dd"),
        ("metapeds_player.rpf", "player_story000_01_bootschelsea_mr1_001_mid_fh_full.#dd"),
    ],
    "lucia": [
        ("metapeds_player.rpf", "player_story000_00_head_fr1_lat_000_m+hi.#dd"),
        ("metapeds_hand.rpf", "hand_fr1_000_nude_cull+hi.#dd"),
        ("metapeds_player.rpf", "player_story000_00_basetopssports_fr1_000_compression_cc_un_non_full+hi.#dd"),
        ("metapeds_player.rpf", "player_story000_00_pantsjeans_fr1_001_slim_hw_long_full+hi.#dd"),
        ("metapeds_player.rpf", "player_story000_00_bootsankle_fr1_000_mid_mh_full+hi.#dd"),
    ],
}


# ---- writing a replacement ---------------------------------------------------------------------

def build_dgtex(n: int, key: int, png_bytes: bytes, dest: Path) -> dict:
    p = pool(n)
    if key not in p["index_of"]:
        raise ValueError("that texture is not in the pool")
    record = p["records"][p["index_of"][key]]
    info = ttpf.descriptor_fields(record)
    tile = ttpf.tile_for_mode(info["mode"])
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False, dir=CACHE) as t:
        t.write(png_bytes)
        tmp_png = Path(t.name)
    try:
        w, h, mips, fmt, raw, layout = ttpf.encode_png(tmp_png, info["format"], info["mips"], tile,
                                                         size=(info["width"], info["height"]))
    finally:
        tmp_png.unlink(missing_ok=True)
    pieces = ttpf.template_pieces(p, record, len(raw)) or ttpf.level_pieces(layout)
    if len(pieces) > 32 or sum(pieces) != len(raw):
        raise ValueError("could not split the texture data into at most 32 pieces")
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(".dgtex.part")
    dgtex.write_dgtex(part, action=dgtex.REPLACE, key=key, record=record, align=tile, pool_rel=POOLS[n],
                      data=raw, pieces=pieces)
    check = dgtex.read_dgtex(part)  # validate before it goes live
    if check["key"] != key or len(check["data"]) != len(raw):
        part.unlink(missing_ok=True)
        raise ValueError("the written file did not validate")
    os.replace(part, dest)  # atomic: the live plugin never sees half a file
    return {"width": w, "height": h, "format": ttpf.format_name(fmt), "mips": mips, "bytes": len(raw), "file": str(dest)}


def _owned_live(cfg: dict) -> tuple[list, int | None]:
    """What the leonida-wardrobe.asi plugin last wrote: the owned items of whoever was being played."""
    exact = Path(cfg["vodka_dir"]) / "mods" / "leonida" / "wardrobe_owned.txt"
    try:
        lines = exact.read_text(encoding="ascii").split()
        owned = [x.upper() for x in lines if len(x) == 8 and all(c in "0123456789ABCDEFabcdef" for c in x)]
        return owned, int(exact.stat().st_mtime)
    except (OSError, ValueError):
        return [], None


def wardrobe_state(cfg: dict, w: str = "jason") -> dict:
    """The character's wardrobe items (names, categories, prints) and what they own in the game.
    The plugin reads whoever you play; each read is kept per character, so switching shows the last one."""
    d = json.loads((CAT / "wardrobe_items.json").read_text(encoding="utf-8"))
    g_of = {o["h"]: o["g"] for o in d["items"]}
    mine = CHARACTERS[w]["g"]
    items = [o for o in d["items"] if o["g"] in (0, mine)]  # 0 = anyone
    owned, at = _owned_live(cfg)
    if owned:
        n = {gg: sum(1 for h in owned if g_of.get(h) == gg) for gg in (1, 2)}
        live_who = "jason" if n[1] >= n[2] else "lucia"
        save = DATA / f"owned_{live_who}.json"
        try:
            old = json.loads(save.read_text(encoding="utf-8")) if save.exists() else {}
        except ValueError:
            old = {}
        if old.get("at") != at:
            save.write_text(json.dumps({"at": at, "owned": owned}), encoding="utf-8")
    keep = DATA / f"owned_{w}.json"
    try:
        k = json.loads(keep.read_text(encoding="utf-8"))
        owned, at = k["owned"], k["at"]
    except (OSError, ValueError, KeyError):
        owned, at = [], None
    plugin = Path(cfg["vodka_dir"]) / "plugins" / "leonida-wardrobe.asi"
    return {"items": items, "categories": d["categories"], "source": d["source"], "owned": owned,
            "scanned_at": at, "who": w, "who_name": CHARACTERS[w]["name"],
            "plugin_installed": plugin.exists(), "script_installed": plugin.exists()}


def wardrobe_scan(cfg: dict) -> str:
    """Install the wardrobe script with a fresh STAMP; VISE reloads it and it reads the wardrobe again."""
    import re
    dest = Path(cfg["vodka_dir"]) / "scripts" / WARDROBE_SCRIPT.name
    text = re.sub(r"local STAMP = \d+", f"local STAMP = {int(time.time())}", WARDROBE_SCRIPT.read_text(encoding="utf-8"), count=1)
    part = dest.with_suffix(".luau.part")
    part.write_text(text, encoding="utf-8", newline="\n")
    os.replace(part, dest)
    return str(dest)


def poke_refresh(cfg: dict) -> str | None:
    """Rewrite the refresh script with a fresh STAMP; VISE hot-reloads it and re-dresses the player once."""
    if not (cfg.get("install_to_vodka") and cfg.get("auto_refresh")) or not REFRESH.exists():
        return None
    import re
    dest = Path(cfg["vodka_dir"]) / "scripts" / REFRESH.name
    text = re.sub(r"local STAMP = \d+", f"local STAMP = {int(time.time())}", REFRESH.read_text(encoding="utf-8"), count=1)
    part = dest.with_suffix(".luau.part")
    part.write_text(text, encoding="utf-8")
    os.replace(part, dest)
    return str(dest)


def vise_log_tail(cfg: dict, lines: int = 40) -> list[str]:
    log = Path(cfg["vodka_dir"]) / "vise.log"
    try:
        with open(log, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 200_000))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    return [ln for ln in text.splitlines() if "vise-textures" in ln or "leonida:" in ln][-lines:]


def print_status(cfg: dict, key: str) -> str:
    """Where a print stands in the running game, read from the plugin's log: sent / shown / not loaded."""
    key = key.upper()
    for ln in reversed(vise_log_tail(cfg, 4000)):
        if key not in ln:
            if "textures folder:" in ln:      # the last game start did not load it (its lines follow this one)
                return "restart"
            continue
        if "read " + key + " again" in ln or ("read " + key + ":" in ln):
            return "shown"
        if "live: updated " + key in ln:
            return "waiting"
        if "replacing " + key in ln:
            return "startup"
        if "not one of the textures planned" in ln:
            return "restart"
    return "unknown"


def plugin_status(cfg: dict) -> dict:
    asi = Path(cfg["vodka_dir"]) / "plugins" / "vise-textures.asi"
    live = False
    try:
        live = b"Leonida Studio live reload" in asi.read_bytes()
    except OSError:
        pass
    return {"plugin_found": asi.exists(), "live_plugin": live}


# ---- app: setup, plugins, catalogue, restore ---------------------------------------------------

NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
build_progress: dict = {"running": False}


def game_running() -> bool:
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq vodka.exe", "/NH", "/FO", "CSV"], capture_output=True,
                       text=True, creationflags=NOWIN)
    return "vodka.exe" in r.stdout.lower()


def vise_version(vodka: Path) -> str | None:
    try:
        return json.loads((vodka / "vise-bundle.json").read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError):
        return None


def _same(a: Path, b: Path) -> bool:
    try:
        return a.stat().st_size == b.stat().st_size and a.read_bytes() == b.read_bytes()
    except OSError:
        return False


PLUGIN_FILES = [("plugins", "vise-textures.asi"), ("plugins", "leonida-wardrobe.asi"),
                ("scripts", "leonida_studio_refresh.luau")]


def plugins_state(cfg: dict) -> dict:
    v = Path(cfg["vodka_dir"])
    out = {}
    for sub, name in PLUGIN_FILES:
        dest, ours = v / sub / name, PAYLOAD / sub / name
        if name.endswith(".luau"):
            state = "installed" if dest.exists() else "missing"
        else:
            state = "installed" if _same(dest, ours) else ("other" if dest.exists() else "missing")
            if state == "other" and name == "vise-textures.asi":
                try:
                    if b"Leonida Studio live reload" in dest.read_bytes():
                        state = "installed"     # an older build of ours
                except OSError:
                    pass
        out[name] = state
    out["ok"] = all(x == "installed" for x in out.values())
    return out


def install_plugins(cfg: dict) -> dict:
    """Put Leonida Studio's plugins into VODKA. The original vise-textures.asi is kept in
    <data>\\backups\\vodka and goes back with 'Remove from VODKA'."""
    v = Path(cfg["vodka_dir"])
    if not (v / "plugins").is_dir():
        return {"error": "VODKA's plugins folder was not found."}
    if game_running():
        return {"error": "Close the game first: VODKA keeps its plugins open while it runs."}
    bk = DATA / "backups" / "vodka"
    bk.mkdir(parents=True, exist_ok=True)
    orig = v / "plugins" / "vise-textures.asi"
    if orig.exists() and not (bk / "vise-textures.asi").exists() and not _same(orig, PAYLOAD / "plugins" / "vise-textures.asi"):
        if b"Leonida Studio live reload" not in orig.read_bytes():
            (bk / "vise-textures.asi").write_bytes(orig.read_bytes())
    done = []
    for sub, name in PLUGIN_FILES:
        dest = v / sub / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".leonida-new")
        tmp.write_bytes((PAYLOAD / sub / name).read_bytes())
        os.replace(tmp, dest)
        done.append(f"{sub}\\{name}")
    tex = v / "mods" / "textures"
    tex.mkdir(parents=True, exist_ok=True)
    if cfg.get("game_dir"):
        (tex / "game-folder.txt").write_text(cfg["game_dir"], encoding="utf-8")
    cfg["install_to_vodka"] = True
    save_config(cfg)
    return {"installed": done, "backup": str(bk)}


def uninstall_plugins(cfg: dict) -> dict:
    v = Path(cfg["vodka_dir"])
    if game_running():
        return {"error": "Close the game first: VODKA keeps its plugins open while it runs."}
    bk = DATA / "backups" / "vodka" / "vise-textures.asi"
    out = []
    if bk.exists():
        (v / "plugins" / "vise-textures.asi").write_bytes(bk.read_bytes())
        out.append("vise-textures.asi restored to VODKA's own")
    else:
        out.append("no backup of VODKA's vise-textures.asi: kept as it is (reinstall VISE from VODKA to get the original)")
    for sub, name in PLUGIN_FILES[1:]:
        f = v / sub / name
        if f.exists():
            f.unlink()
            out.append(f"{name} removed")
    cfg["install_to_vodka"] = False
    save_config(cfg)
    return {"done": out}


def detect_vodka() -> list:
    c = Path(os.environ.get("LOCALAPPDATA", "")) / "VODKA"
    return [str(c)] if (c / "vise.ini").exists() or (c / "vodka.exe").exists() else []


def detect_games() -> list:
    """Folders that hold the game: where VODKA's textures plugin points, the running game, then a
    short search of the usual places."""
    found: list = []

    def add(p):
        try:
            p = Path(p)
            if catalogue_builder.looks_like_game(p) and str(p) not in found:
                found.append(str(p))
        except OSError:
            pass
    cfg = load_config()
    if cfg.get("game_dir"):
        add(cfg["game_dir"])
    for v in detect_vodka():
        f = Path(v) / "mods" / "textures" / "game-folder.txt"
        if f.exists():
            add(f.read_text(encoding="utf-8", errors="replace").strip())
    r = subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Get-Process vodka -ErrorAction SilentlyContinue | ForEach-Object { $_.Modules } | "
                        "Where-Object { $_.ModuleName -like 'game_*.exe' } | Select-Object -ExpandProperty FileName"],
                       capture_output=True, text=True, creationflags=NOWIN, timeout=20)
    for ln in r.stdout.splitlines():
        if ln.strip():
            add(Path(ln.strip()).parent)
    home = Path.home()
    roots = [home / "Desktop", home / "Downloads", home / "Documents", home / "Games"]
    for d in "CDEFGH":
        roots += [Path(f"{d}:/XboxGames"), Path(f"{d}:/Games"), Path(f"{d}:/")]
    for root in roots:
        if len(found) >= 6:
            break
        try:
            if not root.is_dir():
                continue
            for a in root.iterdir():
                if not a.is_dir() or a.name.startswith(("$", ".")) or a.name in ("Windows", "Program Files", "Program Files (x86)", "ProgramData", "Users"):
                    continue
                add(a)
                try:
                    for b in a.iterdir():
                        if b.is_dir():
                            add(b)
                            add(b / "Content")
                except OSError:
                    pass
        except OSError:
            pass
    return found


def browse_folder(title: str, start: str) -> str:
    """Windows' own folder picker."""
    ps = ("Add-Type -AssemblyName System.Windows.Forms; $f = New-Object System.Windows.Forms.FolderBrowserDialog; "
          f"$f.Description = '{title.replace(chr(39), '')}'; $f.UseDescriptionForTitle = $true; "
          f"$f.SelectedPath = '{start.replace(chr(39), '')}'; "
          "$w = New-Object System.Windows.Forms.Form -Property @{TopMost = $true}; "
          "if ($f.ShowDialog($w) -eq 'OK') { $f.SelectedPath }")
    r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps], capture_output=True, text=True,
                       creationflags=NOWIN)
    return r.stdout.strip()


# ---- updates ------------------------------------------------------------------------------------
# New versions are GitHub releases of the repository named in app/update.json. Checking sends GitHub
# nothing but a plain request (no account, no data about you). An installed copy can update itself:
# it downloads the release's installer, checks it against the SHA-256 GitHub publishes for it, and runs
# it silently; the installer closes Leonida Studio, updates it and opens it again.
UPDATE_CFG = APP / "update.json"
update_progress: dict = {}
_update_cache: dict = {}


def _vtuple(v: str) -> tuple:
    import re
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3]) or (0,)


def update_repo() -> str:
    try:
        return json.loads(UPDATE_CFG.read_text(encoding="utf-8")).get("repo", "").strip()
    except (OSError, ValueError):
        return ""


def check_update(force: bool = False) -> dict:
    repo = update_repo()
    if not repo:
        return {"enabled": False, "current": VERSION}
    if not force and _update_cache.get("at", 0) > time.time() - 3600:
        return _update_cache["info"]
    import urllib.request
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/latest",
                                 headers={"User-Agent": f"LeonidaStudio/{VERSION}", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            rel = json.loads(r.read().decode("utf-8"))
    except Exception as e:  # noqa: BLE001 - offline, no release yet, rate limit
        return {"enabled": True, "current": VERSION, "error": f"Could not reach GitHub ({type(e).__name__})."}
    latest = rel.get("tag_name", "").lstrip("vV")
    # GitHub turns spaces in file names into dots: compare letters and digits only
    flat = lambda n: "".join(ch for ch in n.lower() if ch.isalnum())  # noqa: E731
    asset = next((a for a in rel.get("assets", []) if a.get("name", "").lower().endswith(".exe")
                  and flat(a["name"]).startswith("leonidastudiosetup")), None)
    info = {"enabled": True, "current": VERSION, "latest": latest, "page": rel.get("html_url"),
            "notes": (rel.get("body") or "")[:4000], "published": rel.get("published_at"),
            "available": bool(latest) and _vtuple(latest) > _vtuple(VERSION),
            "installable": bool(asset and (asset.get("digest") or "").startswith("sha256:")) and (APP / "installed.txt").exists(),
            "asset": asset and {"name": asset["name"], "url": asset["browser_download_url"], "size": asset.get("size"),
                                "digest": asset.get("digest")}}
    _update_cache.update(at=time.time(), info=info)
    return info


def install_update() -> dict:
    """Download the new installer, verify it and hand over to it (installed copies only)."""
    info = check_update(force=True)
    if not info.get("available") or not info.get("installable"):
        raise ValueError("No update that can be installed from here.")
    if update_progress.get("running"):
        raise ValueError("Already updating.")
    a = info["asset"]
    update_progress.clear()
    update_progress.update(running=True, done=0, total=a.get("size") or 0, stage="download", error=None)

    def job():
        import hashlib
        import urllib.request
        try:
            d = DATA / "updates"
            d.mkdir(exist_ok=True)
            dest = d / f"Leonida Studio Setup {info['latest']}.exe"
            part = dest.with_suffix(".part")
            h = hashlib.sha256()
            req = urllib.request.Request(a["url"], headers={"User-Agent": f"LeonidaStudio/{VERSION}"})
            with urllib.request.urlopen(req, timeout=30) as r, open(part, "wb") as f:
                while True:
                    chunk = r.read(1 << 16)
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    update_progress["done"] += len(chunk)
            if "sha256:" + h.hexdigest() != a["digest"]:
                part.unlink(missing_ok=True)
                raise ValueError("The download did not match GitHub's checksum, so it was not installed.")
            os.replace(part, dest)
            update_progress["stage"] = "install"
            subprocess.Popen([str(dest), "/S", "/update", f"/D={APP.parent}"], cwd=str(d),
                             creationflags=0x00000008 | 0x00000200)  # DETACHED_PROCESS | NEW_PROCESS_GROUP
        except Exception as e:  # noqa: BLE001
            update_progress.update(running=False, error=str(e))
    threading.Thread(target=job, daemon=True).start()
    return {"started": True}


def catalogue_state(cfg: dict) -> dict:
    fp = CAT / "fingerprint.json"
    have = (CAT / "catalogue.json").exists() and (CAT / "wardrobe_items.json").exists()
    info = {"built": have, "stale": False, "built_at": None, "prints": None}
    if fp.exists():
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
            info.update(built_at=d.get("built_at"), prints=d.get("prints"))
            if cfg.get("game_dir") and catalogue_builder.looks_like_game(Path(cfg["game_dir"])):
                now = catalogue_builder.fingerprint(Path(cfg["game_dir"]))
                info["stale"] = now != d.get("files") or d.get("version") != catalogue_builder.VERSION
        except (OSError, ValueError):
            pass
    elif have:
        info["legacy"] = True      # built before fingerprints existed
    if have and not (CAT / "lucia_garments.json").exists():
        info["stale"] = True        # built before Lucia's clothes were read
    return info


def start_build(cfg: dict) -> None:
    global _garments_cache, _item_models_cache, _partners
    build_progress.clear()
    build_progress.update(running=True, percent=0, label="Starting", detail="")

    def job():
        global _garments_cache, _item_models_cache, _partners
        catalogue_builder.Builder(Path(cfg["game_dir"]), APP, CAT, build_progress).run()
        _item_models_cache = _partners = None
        _garments_cache.clear()
    threading.Thread(target=job, daemon=True).start()


def restore_all(cfg: dict, delete: bool = False) -> dict:
    """Give the game back every original texture: your prints, live-ready copies and stitched logos.
    Live (the game shows the originals again) unless delete=True, which removes the files (restart)."""
    d = out_dir(cfg)
    n = failed = 0
    for f in sorted(d.glob("*.dgtex")) if d.exists() else []:
        stem = f.stem
        try:
            pool_n, key = int(stem.split("_")[0][1:]), int(stem.split("_")[1], 16)
        except (ValueError, IndexError):
            continue
        if delete:
            f.unlink(missing_ok=True)
            n += 1
            continue
        try:
            raw = stock_raw_many(pool_n, [key]).get(key)
            if raw is None:
                f.unlink(missing_ok=True)
            else:
                write_raw_dgtex(pool_n, key, raw, f)
            n += 1
        except Exception:  # noqa: BLE001
            failed += 1
    if delete:
        set_prepared(set())
    else:
        set_prepared({f.stem for f in d.glob("*.dgtex")} if d.exists() else set())
    for f in (DESIGNS / "thumbs").glob("*.webp") if (DESIGNS / "thumbs").exists() else []:
        f.unlink(missing_ok=True)       # the wardrobe stops showing them as yours; layers stay to reuse
    poke_refresh(cfg)
    return {"restored": n, "failed": failed, "deleted": delete}


def _dir_size(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0


def clear_cache() -> dict:
    import shutil
    freed = _dir_size(CACHE)
    for sub in ("renders", "models"):
        shutil.rmtree(CACHE / sub, ignore_errors=True)
    for f in CACHE.glob("*.png"):
        f.unlink(missing_ok=True)
    return {"freed": freed - _dir_size(CACHE)}


def open_folder(cfg: dict, which: str) -> dict:
    target = {"designs": DESIGNS, "data": DATA, "vodka": Path(cfg["vodka_dir"]), "game": Path(cfg.get("game_dir") or "."),
              "mods": out_dir(cfg), "licenses": APP / "licenses"}.get(which)
    if target is None or not target.exists():
        return {"error": "folder not found"}
    os.startfile(str(target))
    return {"opened": str(target)}


def app_status(cfg: dict) -> dict:
    v = Path(cfg["vodka_dir"])
    game_ok = bool(cfg.get("game_dir")) and catalogue_builder.looks_like_game(Path(cfg["game_dir"]))
    mods = out_dir(cfg)
    files = list(mods.glob("*.dgtex")) if mods.exists() else []
    prep = prepared()
    return {"version": VERSION, "config": cfg, "data_dir": str(DATA), "game_ok": game_ok,
            "vodka_ok": (v / "vise.ini").exists() or (v / "vise-bundle.json").exists(),
            "vise_version": vise_version(v), "game_running": game_running(), "plugins": plugins_state(cfg),
            "catalogue": catalogue_state(cfg), "build": build_progress,
            "mine": len([f for f in files if f.stem not in prep]), "prepared": len([f for f in files if f.stem in prep]),
            "mods_bytes": sum(f.stat().st_size for f in files), "cache_bytes": _dir_size(CACHE),
            "designs": len(list(DESIGNS.glob("*.leonida.json"))) if DESIGNS.exists() else 0,
            "backup_of_vodka_plugin": (DATA / "backups" / "vodka" / "vise-textures.asi").exists()}


# ---- HTTP -------------------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj).encode())

    def _file(self, path: Path, ctype: str):
        try:
            self._send(200, path.read_bytes(), ctype)
        except OSError:
            self._send(404, b"not found", "text/plain")

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path in ("/", "/shell", "/shell.html"):
                return self._file(APP / "static" / "shell.html", "text/html; charset=utf-8")
            if u.path in ("/editor", "/index.html"):
                return self._file(APP / "static" / "index.html", "text/html; charset=utf-8")
            if u.path in ("/settings", "/settings.html"):
                return self._file(APP / "static" / "settings.html", "text/html; charset=utf-8")
            if u.path in ("/theme.css", "/native.js"):
                return self._file(APP / "static" / u.path.lstrip("/"), "text/css" if u.path.endswith(".css") else "text/javascript")
            if u.path.startswith("/licenses/") and ".." not in u.path:
                return self._file(APP / "licenses" / u.path[len("/licenses/"):], "text/plain; charset=utf-8")
            if u.path == "/api/app":
                return self._json(app_status(load_config()))
            if u.path == "/api/catalogue/progress":
                return self._json(build_progress)
            if u.path == "/api/setup/detect":
                return self._json({"games": detect_games(), "vodka": detect_vodka()})
            if u.path == "/api/catalogue":
                return self._file(CAT / "catalogue.json", "application/json")
            if u.path.startswith("/thumbs/") and ".." not in u.path:
                return self._file(CAT / u.path.lstrip("/"), "image/webp")
            if u.path == "/api/texture":
                return self._file(stock_png(int(q["pool"]), int(q["key"], 16)), "image/png")
            if u.path.startswith("/designs/") and ".." not in u.path:
                f = DESIGNS / u.path[len("/designs/"):]
                ct = {"webp": "image/webp", "png": "image/png", "json": "application/json"}.get(f.suffix.lstrip("."), "application/octet-stream")
                return self._file(f, ct)
            if u.path in ("/icon.png", "/favicon.ico"):
                return self._file(APP / "static" / "icon.png", "image/png")
            if u.path in ("/wardrobe", "/wardrobe.html"):
                return self._file(APP / "static" / "wardrobe.html", "text/html; charset=utf-8")
            if u.path == "/api/update/check":
                return self._json(check_update(force=q.get("force") == "1"))
            if u.path == "/api/update/progress":
                return self._json(update_progress)
            if u.path == "/api/wardrobe":
                cfg = load_config()
                return self._json(wardrobe_state(cfg, who(cfg, q)))
            if u.path in ("/viewer", "/viewer.html"):
                return self._file(APP / "static" / "viewer.html", "text/html; charset=utf-8")
            if u.path in ("/3d", "/3d.html"):
                return self._file(APP / "static" / "studio3d.html", "text/html; charset=utf-8")
            if u.path.startswith("/vendor/") and ".." not in u.path:
                return self._file(APP / "static" / u.path.lstrip("/"), "text/javascript")
            if u.path == "/api/garments":
                w = who(None, q)
                return self._json({"garments": garments(w), "mannequin": MANNEQUIN[w], "who": w,
                                   "who_name": CHARACTERS[w]["name"]})
            if u.path.startswith("/garment_thumbs/") and ".." not in u.path:
                name = u.path.split("/")[-1]
                if (CAT / "jason" / name).exists():   # pictures from the first catalogue
                    return self._file(CAT / "jason" / name, "image/png")
                g = next((g for w in CHARACTERS for g in garments(w) if f"{g['key']}.png" == name), None)
                if not g:
                    return self._json({"error": "unknown garment"}, 404)
                out = render_path(g["archive"], g["file"])
                if out.exists():
                    return self._file(out, "image/png")
                render_later(g["archive"], g["file"])
                return self._json({"pending": True}, 202)
            if u.path == "/api/item_models":
                return self._json(item_models())
            if u.path == "/api/render":
                out = render_path(q["archive"], q["file"])
                if out.exists():
                    return self._file(out, "image/png")
                render_later(q["archive"], q["file"])   # answer now; the page asks again in a few seconds
                return self._json({"pending": True}, 202)
            if u.path == "/api/model":
                return self._file(model_glb(q["archive"], q["file"]), "model/gltf-binary")
            if u.path == "/api/print_items":
                return self._file(CAT / "print_items.json", "application/json; charset=utf-8")
            if u.path == "/api/testnum":
                tp = ROOT / "test-prints" / "test-print-numbers.json"
                nums = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else {}
                return self._json(nums.get(str(int(q["n"])), {}))
            if u.path == "/api/state":
                cfg = load_config()
                d = out_dir(cfg)
                prep = prepared()
                files = sorted(f.stem for f in d.glob("*.dgtex")) if d.exists() else []
                mine = [x for x in files if x not in prep]
                return self._json({"config": cfg, "out_dir": str(d), "installed": mine, **plugin_status(cfg),
                                   "log": vise_log_tail(cfg), "designs": designs_index(),
                                   "prepared": [x for x in files if x in prep], "prep_job": prep_job,
                                   "print_status": print_status(cfg, q["key"]) if q.get("key") else None})
        except Exception as e:  # noqa: BLE001
            return self._json({"error": str(e)}, 500)
        self._send(404, b"not found", "text/plain")

    def do_POST(self):
        u = urlparse(self.path)
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            cfg = load_config()
            if u.path == "/api/apply":
                n, key = int(body["pool"]), int(body["key"], 16)
                png = base64.b64decode(body["png"].split(",", 1)[-1])
                t0 = time.time()
                info = build_dgtex(n, key, png, out_dir(cfg) / f"d{n}_{key:016X}.dgtex")
                save_design(n, key, png, body.get("design"))
                mark_mine([f"d{n}_{key:016X}"])
                if body.get("embroidery", cfg.get("embroidery", True)):
                    info["normals"] = build_partner_normals(n, key, png, cfg)
                    mark_mine([f"d{x['pool']}_{x['key']}" for x in info["normals"]])
                info["ms"] = int((time.time() - t0) * 1000)
                info["refresh"] = poke_refresh(cfg)
                return self._json(info)
            if u.path == "/api/remove":
                rn, rk = int(body["pool"]), int(body["key"], 16)
                f = out_dir(cfg) / f"d{rn}_{rk:016X}.dgtex"
                live_back = revert_to_stock(cfg, rn, rk) if f.exists() else False  # original back in place, live
                # the game gets the original back; your layers stay in designs\ so you can apply them again
                (DESIGNS / "thumbs" / f"{f.stem}.webp").unlink(missing_ok=True)
                (DESIGNS / f"{f.stem}.png").unlink(missing_ok=True)
                return self._json({"removed": str(f), "live_back": live_back, "normals_removed": remove_partner_normals(int(body["key"], 16), cfg)})
            if u.path == "/api/wardrobe/scan":
                # the wardrobe plugin keeps the owned list current by itself; the old scan script is gone
                return self._json({"script": None, "asked_at": int(time.time())})
            if u.path == "/api/prepare_estimate":
                todo, need, have = prep_todo(cfg, body.get("prints", []))
                return self._json({"count": len(todo), "bytes": need, "have": have, "cap": PREP_CAP})
            if u.path == "/api/prepare":
                todo, need, have = prep_todo(cfg, body.get("prints", []))
                if have + need > PREP_CAP:
                    return self._json({"error": f"too much: {(have + need) >> 20} MB (limit {PREP_CAP >> 20} MB). Pick fewer items."}, 400)
                if prep_job["running"]:
                    return self._json({"error": "already preparing"}, 409)
                threading.Thread(target=prepare_prints, args=(cfg, body.get("prints", [])), daemon=True).start()
                return self._json({"started": True})
            if u.path == "/api/unprepare":
                return self._json({"removed": unprepare(cfg)})
            if u.path == "/api/config":
                for k in ("install_to_vodka", "auto_refresh", "embroidery", "setup_done", "tour_done", "accepted_terms"):
                    if k in body:
                        cfg[k] = bool(body[k])
                if body.get("character") in CHARACTERS:
                    cfg["character"] = body["character"]
                if "check_updates" in body:
                    cfg["check_updates"] = bool(body["check_updates"])
                for k in ("game_dir", "vodka_dir"):
                    if k in body:
                        v = str(body[k]).strip().strip('"')
                        if k == "game_dir" and v and not catalogue_builder.looks_like_game(Path(v)):
                            return self._json({"error": "That folder does not look like the game folder (data\\ttdb\\peds is missing)."}, 400)
                        if k == "vodka_dir" and v and not (Path(v) / "vise.ini").exists() and not (Path(v) / "vise-bundle.json").exists():
                            return self._json({"error": "That folder does not look like VODKA with VISE (vise.ini is missing)."}, 400)
                        cfg[k] = v
                        _pool_cache.clear()
                save_config(cfg)
                return self._json({"config": cfg, "out_dir": str(out_dir(cfg))})
            if u.path == "/api/update/install":
                try:
                    return self._json(install_update())
                except ValueError as e:
                    return self._json({"error": str(e)}, 400)
            if u.path == "/api/setup/browse":
                return self._json({"path": browse_folder(body.get("title", "Choose a folder"), body.get("start", ""))})
            if u.path == "/api/setup/install_plugins":
                return self._json(install_plugins(cfg))
            if u.path == "/api/setup/uninstall_plugins":
                return self._json(uninstall_plugins(cfg))
            if u.path == "/api/catalogue/build":
                if build_progress.get("running"):
                    return self._json({"error": "already building"}, 409)
                if not catalogue_builder.looks_like_game(Path(cfg["game_dir"] or ".")):
                    return self._json({"error": "Choose the game folder first."}, 400)
                start_build(cfg)
                return self._json({"started": True})
            if u.path == "/api/restore_all":
                return self._json(restore_all(cfg, delete=bool(body.get("delete"))))
            if u.path == "/api/cache/clear":
                return self._json(clear_cache())
            if u.path == "/api/open_url":
                url = str(body.get("url", ""))
                if url.startswith(("https://", "http://")) and "127.0.0.1" not in url:
                    os.startfile(url)
                return self._json({"ok": True})
            if u.path == "/api/open":
                return self._json(open_folder(cfg, body.get("which", "")))
        except Exception as e:  # noqa: BLE001
            return self._json({"error": str(e)}, 500)
        self._send(404, b"not found", "text/plain")


def main():
    port = int(os.environ.get("LEONIDA_PORT", "8765"))
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Leonida Studio running on http://127.0.0.1:{port}  (Ctrl+C to stop)")
    try:
        cfg = load_config()
        owned = wardrobe_state(cfg, who(cfg)).get("owned", [])
        threading.Thread(target=warm_renders, args=(owned,), daemon=True).start()
    except Exception:
        pass
    if "--no-browser" not in sys.argv:
        import webbrowser
        webbrowser.open(f"http://127.0.0.1:{port}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
