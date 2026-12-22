# Leonida Studio

A fan-made print editor for **GTA VI single player**, through [VODKA](https://github.com/skuza-oss/vodka) and VISE.
Design the logos and prints on Jason's and Lucia's clothes and see them in the game, live.

Not made, endorsed or supported by Rockstar Games or Take-Two Interactive. **No game files are in this
repository or in the installer**: on first start, Leonida Studio reads the catalogue (prints, items, models)
from the player's own copy of the game.

Logos of real brands belong to their owners. Use them in your own single-player game only, and never sell
designs or mods that contain them.

## Install

Download `Leonida Studio Setup <version>.exe` from [Releases](../../releases) and run it. It installs for
your Windows account only (no admin rights), brings its own Python, and adds a Start menu entry and an
uninstaller. The installer is not code-signed yet, so Windows SmartScreen asks once ("More info" → "Run anyway").

Installed copies check this repository's latest release when they start (can be turned off in
Settings › About) and can update themselves: the new installer is checked against the SHA-256 that GitHub
publishes for it before it runs.

## Folders

| Folder | What it is |
| --- | --- |
| `app/` | The app: Python server (`server.py`), catalogue builder, pages (`static/`), tools (`bin/`), VODKA plugins (`payload/`) |
| `source/` | Source of the native parts: bcunpack (Rust), the live texture plugin and wardrobe reader (C++), the installer (C#) |
| `tools/` | `build_release.py` builds the installer |

## Developing

```powershell
cd app
py -3.14 -m venv venv
venv\Scripts\pip install pillow numpy texture2ddecoder
venv\Scripts\pythonw launcher.pyw
```

Next to `app/`, a `designs/` and `catalogue/` folder make this a developer copy: your work stays in this folder
instead of `%LOCALAPPDATA%\Leonida Studio`.

## Releasing

See [RELEASING.md](RELEASING.md).

## Credits and licences

* **VISE** by letilav0 (MIT). `app/payload/plugins/vise-textures.asi` is its texture plugin with a live-reload change (`source/vise-textures-live`).
* **openRAGE** by Two-Play (GPL-3.0), shipped unmodified as `app/bin/openrage.exe`, source at https://github.com/Two-Play/openRAGE.
* **bcunpack** (GPL-3.0) uses larp-formats from VODKA by skuza-oss (GPL-3.0); source in `source/bcunpack`.
* **Kerosene** wardrobe catalogue by ACDevkit and contributors (MIT): the item list and categories in `app/data/wardrobe_index.json`.
* **three.js** (MIT), **Python** (PSF), **Pillow**, **NumPy**, **texture2ddecoder**.

The installer carries every licence text in `app/licenses/` (built by `tools/build_release.py`).
