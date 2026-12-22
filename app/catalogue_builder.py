"""Builds Leonida Studio's catalogue from the player's own game files (read-only).

Nothing from the game is shipped with Leonida Studio: on first start (and after a game update) this
reads the game with openRAGE and the texture pools with bcunpack and writes, into <data>/catalogue:

  catalogue.json              every print texture (decoration) with its kind and a thumbnail
  thumbs/                     128 px previews of those prints
  normal_partners.json        print -> its embroidery bump maps (from decoration_presets)
  print_items.json            print -> the shop items that use it
  wardrobe_items.json         Jason's wardrobe: names (from the game), categories, prints, colours
  jason_garments.json         Jason's garment models (from his kit)
  jason_garments_extra.json   every other male clothing model
  item_models.json            shop item -> its exact model (from the kit data)
  item_models_approx.json     shop item -> a similar model, where the kit data names none
  fingerprint.json            what the catalogue was built from (to notice game updates)
"""
from __future__ import annotations

import bisect
import collections
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import sys as _sys
_sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import ttpf
import rhash

VERSION = 4
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
BC = {71: 1, 72: 1, 77: 3, 78: 3, 80: 4, 81: 4, 83: 5, 84: 5, 98: 7, 99: 7}
POOLS = {n: rf"data\ttdb\peds\decorations_{n}_3.ttpf" for n in range(4)}
META = {
    "kits_streamed": "packs.rpf/packs/base/data/character_kits_streamed.#mt",
    "jason_kit": "packs.rpf/packs/base/data/character_kits_streamed.rpf/entries/001834_fbf1dae41545b75d.#kit",
    "decoration_presets": "data.rpf/data/decoration_presets.#mt",
    "shop_swatches": "data.rpf/data/dynamic_art/shop_swatches.#mt",
    "catalog_sp": "pack/story000/story000.rpf/data/itemdatabase/catalog_sp.rpf/catalog_sp.#mt",
}
LANG = ["data.rpf/data/lang/american_final.rpf/entries",
        "pack/story000/story000.rpf/data/lang/american_story000.rpf/entries"]
MODELS = "packs.rpf/packs/base/models"
# files whose change means the game was updated
FINGERPRINT_FILES = ["data.rpf", "packs.rpf", r"data\ttdb\peds\decorations_0_3.ttpf",
                     r"data\ttdb\peds\decorations_3_3.ttpf", r"pack\story000\story000.rpf"]

STEPS = [
    ("meta", "Reading the game's clothing data"),
    ("lang", "Reading item names"),
    ("models", "Listing clothing models"),
    ("prints", "Reading every print in the game"),
    ("tables", "Linking items, prints and models"),
]


def fingerprint(game_dir: Path) -> dict:
    out = {}
    for rel in FINGERPRINT_FILES:
        p = game_dir / rel
        try:
            st = p.stat()
            out[rel] = [st.st_size, int(st.st_mtime)]
        except OSError:
            out[rel] = None
    return out


def looks_like_game(game_dir: Path) -> bool:
    return (game_dir / POOLS[0]).is_file() and (game_dir / "packs.rpf").is_file()


class Builder:
    def __init__(self, game_dir: Path, app_dir: Path, out_dir: Path, progress: dict):
        self.game = Path(game_dir)
        self.app = Path(app_dir)
        self.out = Path(out_dir)
        self.p = progress
        self.openrage = str(self.app / "bin" / "openrage.exe")
        self.bcunpack = str(self.app / "bin" / "bcunpack.exe")
        self.work = Path(tempfile.mkdtemp(prefix="leonida-build-"))

    # ---- progress ------------------------------------------------------------------------------
    def step(self, key: str, frac: float = 0.0, detail: str = ""):
        i = [k for k, _ in STEPS].index(key)
        self.p.update(step=key, step_index=i, steps=len(STEPS), label=STEPS[i][1],
                      percent=round(100 * (i + max(0.0, min(1.0, frac))) / len(STEPS), 1), detail=detail)

    def run_or(self, *args, timeout=900) -> subprocess.CompletedProcess:
        r = subprocess.run([self.openrage, "--game", str(self.game), *args], capture_output=True, text=True,
                           timeout=timeout, creationflags=NOWIN, encoding="utf-8", errors="replace")
        return r

    # ---- steps ---------------------------------------------------------------------------------
    def read_meta(self):
        d = self.work / "meta"
        d.mkdir()
        for i, (name, rel) in enumerate(META.items()):
            self.step("meta", i / len(META), name.replace("_", " "))
            r = self.run_or("xml", rel, "-o", str(d / f"{name}.xml"))
            if not (d / f"{name}.xml").exists():
                raise RuntimeError(f"could not read {rel}: {(r.stderr or r.stdout)[-300:]}")
        self.meta = {n: (d / f"{n}.xml") for n in META}

    def read_lang(self):
        self.step("lang", 0.1, "extracting text")
        d = self.work / "lang"
        self.run_or("extract", *LANG, "--as", "xml", "-o", str(d), timeout=1800)
        txt = {}
        files = glob.glob(str(d / "**" / "*.xml"), recursive=True)
        for i, f in enumerate(files):
            raw = Path(f).read_bytes()
            try:
                s = raw.decode("utf-8")
            except UnicodeDecodeError:
                s = raw.decode("cp1252", "replace")
            for m in re.finditer(r'<Item key="hash_([0-9A-F]{8})">\s*<Value[^>]*>\s*<Text>(.*?)</Text>', s, re.S):
                txt.setdefault(m.group(1), m.group(2).replace("&amp;", "&").replace("&apos;", "'")
                               .replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">").strip())
            if i % 20 == 0:
                self.step("lang", 0.1 + 0.9 * i / max(1, len(files)), f"{len(txt):,} texts")
        if not txt:
            raise RuntimeError("no item names found in the game's text files")
        self.text = txt

    def list_models(self):
        self.step("models", 0, "")
        r = self.run_or("ls", MODELS)
        archives = [ln.split()[-1].rstrip("/") for ln in r.stdout.splitlines() if ln.startswith("rpf")]
        archives = [a for a in archives if a.startswith("metapeds_")]
        files = []
        for i, a in enumerate(archives):
            self.step("models", i / max(1, len(archives)), a)
            rr = self.run_or("ls", f"{MODELS}/{a}")
            for ln in rr.stdout.splitlines():
                parts = ln.split()
                if parts and parts[0] == "resource":
                    files.append((a, parts[-1]))
        if not files:
            raise RuntimeError("no clothing models found")
        self.files = files

    def read_prints(self):
        rows = []
        tdir = self.out / "thumbs.new"
        shutil.rmtree(tdir, ignore_errors=True)
        tdir.mkdir(parents=True)
        from PIL import Image
        import numpy as np
        import texture2ddecoder as t2d
        dec = {1: t2d.decode_bc1, 3: t2d.decode_bc3, 4: t2d.decode_bc4, 5: t2d.decode_bc5, 7: t2d.decode_bc7}
        for n in range(4):
            pool = ttpf.read_pool_directory(self.game / POOLS[n])
            chunks = pool["chunks"]
            vas = [c["va"] for c in chunks]
            idx = list(range(pool["count"]))
            for b0 in range(0, len(idx), 150):
                self.step("prints", (n + b0 / len(idx)) / 4, f"pool {n + 1} of 4 · {len(rows):,} prints")
                tmp = Path(tempfile.mkdtemp(dir=self.work))
                jobs, plan = [], []
                for i in idx[b0:b0 + 150]:
                    d = ttpf.descriptor_fields(pool["records"][i])
                    if d["base"] is None or d["format"] not in BC or d["dimension"] not in (0, 1) or d["depth"] != 1:
                        continue
                    if max(d["width"], d["height"]) < 128:
                        continue
                    lay = ttpf.Layout(d["width"], d["height"], d["mips"], d["format"], ttpf.tile_for_mode(d["mode"]))
                    li = thumb_level(lay)            # a smaller mip is enough for a 256 px look
                    lv = lay.levels[li]
                    need = (lv.offset, lv.offset + lv.region) if not lv.tail else (0, lay.tile)
                    parts = []
                    j = bisect.bisect_right(vas, d["base"]) - 1
                    while j < len(chunks) and chunks[j]["va"] < d["base"] + need[1]:
                        c = chunks[j]
                        if c["va"] + c["size"] > d["base"] + need[0]:
                            f = tmp / f"{i}_{j}.bin"
                            jobs.append(f"{pool['path']}\t{c['off']}\t{c['end'] - c['off']}\t{c['codec']}\t{BC[d['format']]}\t{c['size']}\t{f}")
                            parts.append((c["va"], f))
                        j += 1
                    plan.append((i, d, lay, li, parts))
                subprocess.run([self.bcunpack], input="\n".join(jobs), text=True, capture_output=True, creationflags=NOWIN)
                for i, d, lay, li, parts in plan:
                    try:
                        buf = bytearray(lay.size)
                        for va, f in parts:
                            data = f.read_bytes()
                            a = va - d["base"]
                            lo, hi = max(a, 0), min(a + len(data), lay.size)
                            buf[lo:hi] = data[lo - a:hi - a]
                        blocks, w, h = detile_level(lay, buf, li)
                        im = Image.frombytes("RGBA", (w, h), dec[BC[d["format"]]](blocks, w, h), "raw", "BGRA")
                        im = im.crop((0, 0, max(1, d["width"] >> li), max(1, d["height"] >> li)))
                        im.thumbnail((256, 256), Image.LANCZOS)
                    except Exception:  # noqa: BLE001 - a texture we cannot read is left out
                        continue
                    key = f"{pool['keys'][i]:016X}"
                    fmt = ttpf.format_name(d["format"])
                    kind = classify(np.asarray(im, np.float32) / 255, fmt)
                    row = dict(pool=n, idx=i, key=key, fmt=fmt, size=f"{d['width']}x{d['height']}", kind=kind)
                    if kind in ("colour", "mask", "mono"):
                        t = im.copy()
                        t.thumbnail((128, 128), Image.LANCZOS)
                        t.save(tdir / f"d{n}_{key}.webp", "WEBP", quality=82)
                        row["thumb"] = f"thumbs/d{n}_{key}.webp"
                    rows.append(row)
                shutil.rmtree(tmp, ignore_errors=True)
        if len([r for r in rows if "thumb" in r]) < 500:
            raise RuntimeError("too few prints could be read - is this the right game folder?")
        self.rows = rows

    def tables(self):
        self.step("tables", 0.0, "prints")
        rows = self.rows
        cat_rows = [r for r in rows if r["kind"] in ("colour", "mask", "mono")]
        by_key = {r["key"]: r for r in rows}
        write_json(self.out / "catalogue.json.new", cat_rows)

        # embroidery bump maps that go with each print
        t = self.meta["decoration_presets"].read_text(encoding="utf-8")
        part = collections.defaultdict(set)
        for m in re.finditer(r"<hash_5ADAFF50>(.*?)</hash_5ADAFF50>", t, re.S):
            ks = [k.upper() for k in re.findall(r"0x([0-9A-Fa-f]{16})", m.group(1))]
            if not ks or ks[0] not in by_key:
                continue
            for k in ks[1:]:
                r = by_key.get(k)
                if r and r["kind"] == "normal":
                    part[ks[0]].add((r["pool"], k))
        write_json(self.out / "normal_partners.json.new", {k: sorted([list(x) for x in v]) for k, v in part.items()})

        # item labels from the store catalogue + game text
        self.step("tables", 0.2, "shop items")
        cat = self.meta["catalog_sp"].read_text(encoding="utf-8")
        labels = {}
        for m in re.finditer(r'<key value="0x([0-9A-F]{8})" />\s*<value>\s*<hash_E9806307 value="0x\1" />\s*<hash_C9B8217D>(.*?)</hash_C9B8217D>', cat, re.S):
            d = {}
            for f in re.finditer(r'<hash_3165B05D value="0x([0-9A-F]{8})" />\s*<hash_33429E55>\s*<Item value="0x([0-9A-F]{8})" />', m.group(2)):
                d[f.group(1)] = self.text.get(f.group(2))
            labels[m.group(1)] = d

        def name_of(h):
            lab = labels.get(h, {})
            return lab.get("00DCA6E6") or lab.get("1E32A1BB"), lab.get("73186832")

        sw = self.meta["shop_swatches"].read_text(encoding="utf-8")
        deco = {r["key"] for r in cat_rows}
        print_items = collections.defaultdict(set)
        prints_of, colours_of = {}, {}
        for m in re.finditer(r'<key value="0x([0-9A-F]{8})" />\s*<value>(.*?)</value>\s*</Item>', sw, re.S):
            h, v = m.group(1), m.group(2)
            nm, col = name_of(h)
            ks = [k for k in dict.fromkeys(re.findall(r"0x([0-9A-F]{16})", v)) if k in deco]
            if nm:
                for k in ks:
                    print_items[k].add(nm + (f" · {col}" if col else ""))
            if ks:
                prints_of[h] = [[by_key[k]["pool"], k, by_key[k]["kind"]] for k in ks]
            keys = re.findall(r"<hash_13E0DF5E>(.*?)</hash_13E0DF5E>", v, re.S)
            cols = re.findall(r"<hash_6F32EE3D>(.*?)</hash_6F32EE3D>", v, re.S)
            if keys and cols:
                colours_of[h] = (re.findall(r"0x([0-9A-F]{16})", keys[0]), [int(x) for x in re.findall(r'value="(\d+)"', cols[0])])
        write_json(self.out / "print_items.json.new", {k: sorted(v) for k, v in print_items.items()})

        # Jason's wardrobe: the Kerosene item list (hashes + categories), names from this game
        self.step("tables", 0.4, "wardrobe")
        idx = json.loads((self.app / "data" / "wardrobe_index.json").read_text(encoding="utf-8"))
        cats = idx["categories"]
        items = []
        for h, ci, g in idx["items"]:
            nm, col = name_of(h)
            if not nm:
                continue
            o = {"h": h, "cat": cats[ci][0], "grp": cats[ci][1], "name": nm, "var": col or "", "g": g,
                 "prints": [list(p) for p in prints_of.get(h, [])]}
            ks, cs = colours_of.get(h, ([], []))
            f = hexc(cs[0]) if cs and ks and ks[0] != "0" * 16 else None
            if f:
                o["fabric"] = f
            for p in o["prints"]:
                if p[1] in ks:
                    i = ks.index(p[1])
                    c = hexc(cs[i]) if i < len(cs) else None
                    if c:
                        p.append(c)
            items.append(o)
        write_json(self.out / "wardrobe_items.json.new",
                   {"source": idx["source"], "categories": [c[0] for c in cats], "items": items})

        # models: file name hash -> file
        self.step("tables", 0.55, "models")
        by_hash = {}
        for a, name in self.files:
            stem = name.rsplit("/", 1)[-1]
            base = stem.rsplit(".", 1)[0]
            for cand in {base, base.split("+")[0], stem}:
                by_hash.setdefault(rhash.mm3_64(cand.lower()), []).append((a, name))

        # Jason's own garments (his kit)
        jk = ET.parse(self.meta["jason_kit"]).getroot()
        hv = lambda n: int(n.text[5:], 16) if n is not None and n.text and n.text.startswith("hash_") else 0  # noqa: E731
        jason = {}
        for st in jk.iter():
            look = st.find("hash_E7CB9E1B")
            if look is None:
                continue
            mk = hv(look.find("hash_41ACF8EB"))
            if mk and mk in by_hash:
                a, f = by_hash[mk][0]
                if f.endswith(".#dd"):
                    stem = f[:-4]
                    base = re.sub(r"^(player_story\d+_\d+_|cs_jason_|u_m_m_[a-z_]+?_)", "", stem)
                    jason[f"{mk:016X}"] = dict(key=f"{mk:016X}", archive=a, file=f, name=stem,
                                               cat=base.split("_")[0], player=stem.startswith("player_story"))
        jg = sorted(jason.values(), key=lambda r: (r["cat"], r["name"]))
        write_json(self.out / "jason_garments.json.new", jg)

        skip = re.compile(r"^(head|hc_|u_|sc_|s01_|cs_|a_head|hair|beard|brows|lashes|mustache|chops|chin|stubble|teeth|eyes|eyecaps|bodyhair|chesthair|leghair|armpithair|genitalhair|piercing|bodypiercing|mannequin|proxycap|specialcase|scextra|defaultmale|legacyped|tagname|feet|hand|fingernails|costume|wigs|dirtycop|armor_)")
        have = {(g["archive"], g["file"]) for g in jg}
        best = {}
        for a, f in self.files:
            if "_mr1_" not in f or "cull" in f or not f.endswith(".#dd") or f.startswith("player_story"):
                continue
            c = f.split("_mr1_")[0]
            if skip.match(c):
                continue
            stem = f[:-4].replace("+hi", "")
            cur = best.get(stem)
            if cur is None or ("+hi" in f and "+hi" not in cur[1]):
                best[stem] = (a, f, c)
        extra = [{"key": hashlib.sha1(f"{a}/{f}".encode()).hexdigest()[:16].upper(), "archive": a, "file": f,
                  "name": f[:-4], "cat": c, "player": False, "extra": True}
                 for _, (a, f, c) in sorted(best.items()) if (a, f) not in have]
        write_json(self.out / "jason_garments_extra.json.new", extra)

        # Lucia: her own story clothes (starred) and every other women's clothing model
        lbest = {}
        for a, f in self.files:
            if "_fr1_" not in f or "cull" in f or not f.endswith(".#dd"):
                continue
            player = f.startswith("player_story000_00_")
            if f.startswith("player_story") and not player:
                continue
            c = re.sub(r"^player_story000_00_", "", f.split("_fr1_")[0])
            if skip.match(c):
                continue
            stem = f[:-4].replace("+hi", "")
            cur = lbest.get(stem)
            if cur is None or ("+hi" in f and "+hi" not in cur[1]):
                lbest[stem] = (a, f, c, player)
        lucia = [{"key": hashlib.sha1(f"{a}/{f}".encode()).hexdigest()[:16].upper(), "archive": a, "file": f,
                  "name": f[:-4], "cat": c, "player": pl}
                 for _, (a, f, c, pl) in sorted(lbest.items(), key=lambda kv: (kv[1][2], kv[0]))]
        write_json(self.out / "lucia_garments.json.new", lucia)

        # shop item -> exact model, through the kit data
        self.step("tables", 0.7, "exact models")
        root = ET.parse(self.meta["kits_streamed"]).getroot()
        ent = {}
        for it in root.iter("Item"):
            k = it.find("hash_65121749")
            if k is not None and k.get("value"):
                ent[k.get("value").upper().replace("0X", "")] = it

        def models(gid, depth=0):
            e = ent.get(gid)
            if e is None or depth > 4:
                return []
            out = []
            parts = e.find("hash_EBACF18C")
            if parts is not None:
                for p in parts.findall("Item"):
                    m = p.find("hash_E7CB9E1B/hash_41ACF8EB")
                    if m is not None and m.get("value"):
                        v = int(m.get("value"), 16)
                        if v in by_hash:
                            out.append(by_hash[v])
            if not out:
                par = e.find("hash_080EEC39")
                if par is not None and par.get("value") and par.get("value") != "0x00000000":
                    out = models(par.get("value").upper().replace("0X", ""), depth + 1)
            return out

        exact = {}
        for o in items:
            ms = models(o["h"].upper())
            flat = []
            for cands in ms:
                c = sorted(cands, key=lambda x: ("_mr1_" not in x[1], "+hi" not in x[1]))[0]
                if list(c) not in flat:
                    flat.append(list(c))
            if flat:
                exact[o["h"]] = flat
        write_json(self.out / "item_models.json.new", exact)

        self.step("tables", 0.85, "similar models")
        write_json(self.out / "item_models_approx.json.new", approx_models(items, exact, self.files))

    def finish(self):
        names = ["catalogue.json", "normal_partners.json", "print_items.json", "wardrobe_items.json",
                 "jason_garments.json", "jason_garments_extra.json", "lucia_garments.json", "item_models.json", "item_models_approx.json"]
        for n in names:
            os.replace(self.out / f"{n}.new", self.out / n)
        old = self.out / "thumbs"
        if old.exists():
            shutil.rmtree(old, ignore_errors=True)
        os.replace(self.out / "thumbs.new", old)
        write_json(self.out / "fingerprint.json", {"version": VERSION, "built_at": int(time.time()),
                                                    "game_dir": str(self.game), "files": fingerprint(self.game),
                                                    "prints": len([r for r in self.rows if "thumb" in r])})

    def run(self):
        t0 = time.time()
        self.out.mkdir(parents=True, exist_ok=True)
        try:
            self.p.update(running=True, error=None, done=False, started_at=int(t0))
            self.read_meta()
            self.read_lang()
            self.list_models()
            self.read_prints()
            self.tables()
            self.finish()
            self.p.update(percent=100, label="Done", detail=f"{int(time.time() - t0)} s", done=True)
        except Exception as e:  # noqa: BLE001
            self.p.update(error=str(e))
        finally:
            self.p.update(running=False)
            shutil.rmtree(self.work, ignore_errors=True)


# ---- helpers ------------------------------------------------------------------------------------

def write_json(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def hexc(n: int):
    return f"#{n & 255:02x}{n >> 8 & 255:02x}{n >> 16 & 255:02x}" if n >> 24 else None


def classify(a, fmt: str) -> str:
    vis = a[..., 3] > 0.3
    if vis.sum() < 50:
        return "empty"
    px = a[vis][:, :3]
    sat = px.max(1) - px.min(1)
    g = (px[:, 1] > px[:, 0] + 0.15) & (px[:, 1] > px[:, 2] + 0.15)
    # masks paint zones: green (zone 1), red+green (zone 2, orange/yellow), green+blue (zone 3);
    # so red and blue are never both up, and there is always green
    zone = (px[:, [0, 2]].min(1) < 0.12) & (px[:, 1] > 0.12)
    if g.mean() > 0.6 or (zone.mean() > 0.9 and g.mean() > 0.15):
        return "mask"
    if "BC5" in fmt or (abs(px[:, 2].mean() - 0.9) < 0.15 and abs(px[:, 0].mean() - 0.5) < 0.15):
        return "normal"
    if sat.mean() > 0.12:
        return "colour"
    return "mono"


def thumb_level(lay) -> int:
    """The smallest mip that is still at least 256 px and not packed in the mip tail."""
    best = 0
    for i, lv in enumerate(lay.levels):
        if lv.tail or min(lv.across, lv.down) * 4 < 256:
            break
        best = i
    return best


def detile_level(layout, buf, li=0):
    """Untile one mip level (numpy version of detile_level0; same byte order)."""
    import numpy as np
    lv = layout.levels[li]
    el = layout.element
    pat = (ttpf.PATTERNS_4K if layout.tile == 4096 else ttpf.PATTERNS_64K)[el.bit_length() - 1]
    X = np.array([ttpf._part(pat, x + lv.tile_x, True) for x in range(lv.across)], dtype=np.int64)
    if lv.tail:
        Y = np.array([ttpf._part(pat, y + lv.tile_y, False) for y in range(lv.down)], dtype=np.int64)
        at = X[None, :] | Y[:, None]
    else:
        tiles_across = lv.stored_across // layout.tile_across
        ys = np.arange(lv.down)
        Y = np.array([ttpf._part(pat, int(y), False) for y in ys], dtype=np.int64)
        xs = np.arange(lv.across)
        at = (lv.offset + ((ys // layout.tile_down)[:, None] * tiles_across + (xs // layout.tile_across)[None, :]) * layout.tile
              + (X[None, :] | Y[:, None]))
    b = np.frombuffer(bytes(buf), np.uint8)
    out = b[at[..., None] + np.arange(el)]
    return out.tobytes(), lv.across * 4, lv.down * 4


def detile_level0(layout, buf):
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


RULES = [(r"zip ?neck|half ?zip|quarter ?zip", "sweatshirtzipneck"), (r"turtle ?neck|mock ?neck", "sweatshirtturtleneck"),
         (r"windbreaker|track (jacket|top)", "jackettrack"), (r"coach", "jacketcoaching"), (r"bomber", "jacketbomber"),
         (r"baseball jacket|varsity", "jacketbaseball"), (r"racer|racing", "jacketracer"), (r"biker", "jacketbiker"),
         (r"trucker|denim jacket", "jacketdenim"), (r"harrington", "jacketharrington"), (r"chore", "jacketchore"),
         (r"blazer|suit", "jacketblazer"), (r"shacket|overshirt", "jacketshacket"), (r"field|jungle|army", "jacketfield"),
         (r"gilet|vest", "giletcasual"), (r"zip(ped)?.*hoodie|zip hoodie", "hoodiezip"), (r"hoodie", "hoodiepullover"),
         (r"sweatshirt|sweater|crew ?neck|cardigan", "sweatshirtcrewneck"), (r"jacket|coat", "jacketbomber"),
         (r"polo", "tshirtpolo"), (r"henley", "tshirthenley"), (r"raglan", "tshirtraglan"), (r"v-?neck", "tshirtvneck"),
         (r"jersey", "tshirtsports"), (r"tank", "tanktopcasual"), (r"cuban|bowling|hawaiian", "shirtcuban"),
         (r"shirt(?!.*t-shirt)", "shirtcasual"), (r"t-shirt|tee|top", "tshirtcrewneck"), (r"beanie", "hatbeanie"),
         (r"bucket", "hatbucket"), (r"cowboy", "hatcowboy"), (r"fedora", "hatfedora"), (r"visor", "hatvisor"),
         (r"cap|hat", "hatcapcasual"), (r"swim|trunks", "shortsswim"), (r"board", "shortsboard"),
         (r"cargo shorts", "shortscargo"), (r"jean shorts|denim shorts", "shortsjeans"), (r"shorts", "shortssports"),
         (r"jeans", "pantsjeans"), (r"jogger|sweatpants|track ?pants", "pantstrack"), (r"cargo", "pantscargo"),
         (r"chino|trousers|pants", "pantschinos"), (r"sneaker|trainer|high tops|low tops|runners", "shoessneakers"),
         (r"flip ?flops|slides", "shoesflipflops"), (r"loafer", "shoesloafers"), (r"boots", "bootswork"), (r"socks", "sockssports")]
NO_MODEL = ("Tattoos", "Hair Color", "Makeup", "Facial Hair & Brow Color", "Hairstyles", "Facial Hair", "Eyebrows", "Nails")


def approx_models(items, exact, files):
    mods = [(a, f) for a, f in files if "_mr1_" in f and "cull" not in f and f.endswith(".#dd")
            and not f.startswith(("cs_", "hc_", "u_", "sc_", "player_story"))]

    def pick(pre):
        c = [m for m in mods if m[1].startswith(pre + "_mr1_")]
        if not c:
            return None
        c.sort(key=lambda m: (("_regular_" not in m[1]), not re.search(r"_(c|cc)_", m[1]), "+hi" not in m[1], m[1]))
        return list(c[0])

    by_name = {}
    for o in items:
        if o["h"] in exact:
            by_name.setdefault((o["cat"], o["name"]), exact[o["h"]])
    approx = {}
    for o in items:
        if o["h"] in exact or o["g"] == 2 or o["cat"] in NO_MODEL:
            continue
        m = by_name.get((o["cat"], o["name"]))   # another colour of the same item has a known model
        if m:
            approx[o["h"]] = m
            continue
        n = (o["name"] + " " + o["cat"]).lower()
        for rx, pre in RULES:
            if re.search(rx, n):
                m = pick(pre)
                if m:
                    approx[o["h"]] = [m]
                break
    return approx


if __name__ == "__main__":   # build from the command line: catalogue_builder.py <game dir> <out dir>
    import sys
    prog: dict = {}
    b = Builder(Path(sys.argv[1]), Path(__file__).resolve().parent, Path(sys.argv[2]), prog)
    import threading
    th = threading.Thread(target=b.run)
    th.start()
    last = None
    while th.is_alive():
        s = f"{prog.get('percent', 0):5.1f}% {prog.get('label', '')} {prog.get('detail', '')}"
        if s != last:
            print(s, flush=True)
            last = s
        time.sleep(1)
    print("error:", prog["error"]) if prog.get("error") else print("done", prog.get("detail"))
