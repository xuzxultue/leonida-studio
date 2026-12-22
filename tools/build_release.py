"""Builds the Leonida Studio installer: dist\\Leonida Studio Setup <version>.exe

    app\\venv\\Scripts\\python.exe tools\\build_release.py [app folder]

Puts together the program (app folder, without your designs, settings, catalogue or caches),
a private Python runtime (copied from the Python the venv was made with, plus Pillow, NumPy and
texture2ddecoder from the venv), the licences and source the open-source parts need, and
compiles the launcher, the uninstaller and the installer with Windows' own C# compiler.
No game files go into the installer: the catalogue is built on the player's PC.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "app"
VENV = ROOT / "app" / "venv"
DIST = ROOT / "dist"
STAGE = DIST / "stage"
CSC = Path(os.environ["WINDIR"]) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
SRC = ROOT / "source" / "installer"
VODKA_LICENSE = Path(os.environ.get("LOCALAPPDATA", "")) / "VODKA" / "LICENSE"


def version() -> str:
    m = re.search(r'^VERSION = "([^"]+)"', (APP / "server.py").read_text(encoding="utf-8"), re.M)
    return m.group(1)


def copytree(src: Path, dst: Path, skip=()):
    def ignore(d, names):
        return [n for n in names if n in skip or n == "__pycache__" or n.endswith((".pyc", ".log", ".part"))]
    shutil.copytree(src, dst, ignore=ignore)


def stage_app():
    copytree(APP, STAGE / "app", skip={"venv", "cache", "app-window", "config.json", "server.log", "server.err.log",
                                       "installed.txt", "catalogue", "designs", "output", "backups"})


def stage_runtime():
    cfg = dict(ln.split(" = ", 1) for ln in (VENV / "pyvenv.cfg").read_text().splitlines() if " = " in ln)
    base = Path(cfg["home"])
    rt = STAGE / "runtime"
    rt.mkdir(parents=True)
    for f in ["python.exe", "pythonw.exe", "python3.dll", f"python{sys.version_info.major}{sys.version_info.minor}.dll",
              "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"]:
        if (base / f).exists():
            shutil.copy2(base / f, rt / f)
    copytree(base / "DLLs", rt / "DLLs", skip={"_tkinter.pyd", "tcl86t.dll", "tk86t.dll"})
    copytree(base / "Lib", rt / "Lib", skip={"site-packages", "test", "idlelib", "tkinter", "turtledemo", "ensurepip",
                                            "lib2to3", "pydoc_data", "venv"})
    sp = rt / "Lib" / "site-packages"
    sp.mkdir()
    for item in (VENV / "Lib" / "site-packages").iterdir():
        if item.name.startswith(("pip", "_distutils_hack", "distutils-precedence")):
            continue
        (copytree if item.is_dir() else shutil.copy2)(item, sp / item.name)


def stage_licenses(ver: str):
    lic = STAGE / "app" / "licenses"
    lic.mkdir(exist_ok=True)
    site = VENV / "Lib" / "site-packages"
    copies = {
        "VISE-LICENSE.txt": APP / "lib" / "VISE-LICENSE.txt",
        "openRAGE-LICENSE-GPL-3.0.txt": APP / "bin" / "openRAGE-LICENSE.txt",
        "openRAGE-THIRD_PARTY_LICENSES.md": APP / "bin" / "openRAGE-THIRD_PARTY_LICENSES.md",
        "VODKA-larp-formats-LICENSE-GPL-3.0.txt": VODKA_LICENSE,
        "three.js-LICENSE.txt": APP / "static" / "vendor" / "three" / "LICENSE",
        "Python-LICENSE.txt": STAGE / "runtime" / "LICENSE.txt",
        "Pillow-LICENSE.txt": next(site.glob("pillow-*.dist-info/licenses/LICENSE"), None),
        "NumPy-LICENSE.txt": next(site.glob("numpy-*.dist-info/licenses/LICENSE.txt"), None),
        "texture2ddecoder-LICENSE.txt": next(site.glob("texture2ddecoder-*.dist-info/LICENSE"), None),
    }
    missing = []
    for name, src in copies.items():
        if src and Path(src).exists():
            shutil.copy2(src, lic / name)
        else:
            missing.append(name)
    hpp = (ROOT / "source" / "kerosene" / "wardrobe_catalog_data.hpp").read_text(encoding="utf-8")
    head = "\n".join(ln for ln in hpp.splitlines()[:12] if ln.startswith("//"))
    (lic / "Kerosene-NOTICE.txt").write_text(
        "The wardrobe item list and categories (app/data/wardrobe_index.json) come from the Kerosene\n"
        "wardrobe catalogue, via VISE Menu, under the MIT License:\n\n" + head + "\n\n"
        "MIT License text: see VISE-LICENSE.txt (same terms, different copyright holder).\n", encoding="utf-8")
    # source the GPL parts need: bcunpack (uses VODKA's larp-formats), and where openRAGE's source is
    src_zip = lic / "source-bcunpack.zip"
    with zipfile.ZipFile(src_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for f in (ROOT / "source" / "bcunpack").rglob("*"):
            if f.is_file() and "target" not in f.parts:
                z.write(f, f.relative_to(ROOT / "source"))
    with zipfile.ZipFile(lic / "source-vise-textures-live.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for f in (ROOT / "source" / "vise-textures-live").rglob("*"):
            if f.is_file():
                z.write(f, f.relative_to(ROOT / "source"))
    (lic / "NOTICE.txt").write_text(f"""Leonida Studio {ver}
A fan-made print editor for GTA VI single player (through VODKA and VISE).
Not made, endorsed or supported by Rockstar Games or Take-Two Interactive.
No game files are included: the catalogue is read from the player's own copy of the game.
Logos of real brands belong to their owners: use them in your own single-player game only
and never sell designs or mods that contain them.

Open-source parts (each under its own licence, files in this folder):

* VISE (letilav0) - MIT. payload\\plugins\\vise-textures.asi is VISE 0.9.5's vise-textures plugin with
  a live-reload change and a corrected 64K tile pattern; its source is source-vise-textures-live.zip.
  app\\lib\\ttpf.py, dgtex.py, rhash.py come from VISE's tools (MIT).
* openRAGE (Two-Play) - GPL-3.0. bin\\openrage.exe is built unmodified from
  https://github.com/Two-Play/openRAGE commit 5843b37ff872e660030f5ce9551ef570a35e4552 .
  It runs as a separate program. Its corresponding source is at that address; on request we
  provide a copy.
* bcunpack - GPL-3.0, because it uses larp-formats from VODKA (skuza-oss,
  https://github.com/skuza-oss/vodka). Source: source-bcunpack.zip. Runs as a separate program.
* Kerosene wardrobe catalogue (ACDevkit and contributors) - MIT. See Kerosene-NOTICE.txt.
* three.js - MIT.  * Python - PSF License.  * Pillow - MIT-CMU (HPND).  * NumPy - BSD-3-Clause.
* texture2ddecoder - see its licence file.
""", encoding="utf-8")
    return missing


def csc(out: Path, sources, extra=()):
    ico = ROOT / "app" / "leonida.ico"
    args = [str(CSC), "/nologo", "/target:winexe", "/optimize+", f"/out:{out}", f"/win32icon:{ico}",
            "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll", "/r:System.IO.Compression.dll",
            "/r:System.IO.Compression.FileSystem.dll", *extra, *[str(s) for s in sources]]
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"csc failed for {out.name}:\n{r.stdout}\n{r.stderr}")


def main():
    ver = version()
    if STAGE.exists():
        shutil.rmtree(STAGE)
    STAGE.mkdir(parents=True)
    print("app…"); stage_app()
    print("runtime…"); stage_runtime()
    print("licences…"); missing = stage_licenses(ver)
    if missing:
        print("  missing licence files:", ", ".join(missing))
    print("launcher + uninstaller…")
    gen = DIST / "Setup.gen.cs"   # the installer source with this version in it
    gen.write_text(re.sub(r'public const string Version = "[^"]*";', f'public const string Version = "{ver}";',
                          (SRC / "Setup.cs").read_text(encoding="utf-8")), encoding="utf-8")
    csc(STAGE / "Leonida Studio.exe", [SRC / "Launcher.cs"])
    csc(STAGE / "Uninstall Leonida Studio.exe", [gen], ["/define:UNINSTALL"])
    print("payload…")
    payload = DIST / "payload.zip"
    payload.unlink(missing_ok=True)
    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for f in sorted(STAGE.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(STAGE).as_posix())
    print("installer…")
    setup = DIST / f"Leonida Studio Setup {ver}.exe"
    csc(setup, [gen], [f"/resource:{payload},payload.zip"])
    payload.unlink()
    gen.unlink()
    import hashlib
    digest = hashlib.sha256(setup.read_bytes()).hexdigest()
    size = setup.stat().st_size
    print(json.dumps({"installer": str(setup), "mb": round(size / 2**20, 1), "sha256": digest}))


if __name__ == "__main__":
    main()
