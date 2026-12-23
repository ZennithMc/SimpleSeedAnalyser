## SimpleSeedAnalyser (SSA)  v2.2.0
A free seedfinding tool for Minecraft Java, **from 1.0 to 26.4**: Overworld, Large Biomes, Nether and End. Built on **Cubiomes**.
Think of it as an improved Cubiomes Viewer: many additional seedfinding features, and it will keep getting updates.

![A cherry ring in SSA's 3D view, with Photon Shaders](docs/images/3d_view.jpg)
*A seed found with SSA, seen in its 3D view*


## Built to be the best tool for sessions

![A session: 39 conditions, the time each one takes, and the sinkhole it found inside a mountain ring](docs/images/session.png)

- **Much faster**: on the same CPU, about 3 to 5× faster than Cubiomes Viewer on full sessions, and 10 to 50× when looking for biomes in an area, for the same seeds found.\*
- **GPU on top of that**: most structure, biome and climate conditions, spirals and crunchiness can run on your NVIDIA card.
- **Many more conditions**: eyes of a stronghold, broken portals, village houses and forges, dungeons, lava lakes, ravines, exact height with caves, climate centres, crunchiness…
- **Helpers to combine them**: spiral and ring iterators, distance, middle and difference, NOT gates, OR gates with at least, at most or exactly N. Up to 256 conditions in a session.
- **See what slows your session down**: the time each condition takes, how many seeds pass it and its success rate.
- **You choose the order**: SSA tests the cheapest conditions first, or follows the order you set.
- **Results you can read**: click a seed to see where each condition is met on the map, in a Simple or Detailed display.
- **Nothing gets lost**: progress, results and previous versions of your sessions are kept. Cubiomes Viewer's `.session` files open directly.

| A condition: the village you want | The map: villages, ancient city, mansion |
|:---:|:---:|
| ![The village condition](docs/images/village.png) | ![The map with the plans of the structures](docs/images/map.png) |

<sub>\* Against the search code of Cubiomes Viewer 4.1.2, one thread each, no GPU, Java 1.21, December 2026. The gain depends on the session.</sub>


## Much more than sessions

- **See the world in 3D before you play it**: right-click the map and fly through the seed's real terrain, with its caves, trees and structures, block for block (1.18.2+, Overworld). Photon Shaders included.
- **Know what is in the chests**: click a structure to see its loot exactly as in the game, or search for seeds by the loot you want.
- **Crack a seed**: find a world's seed from its trees (1.14 – 1.17), its structures (1.14+) or its End pillars.
- **Draw it, find it**: draw a terrain and find seeds that match it.
- **Checked against the real game**: biomes, structures, loot and 3D terrain are compared with Minecraft itself, version by version.

| Loot: 5 enchanted golden apples in one chest | Crack: a seed from four trees |
|:---:|:---:|
| ![The loot finder](docs/images/loot.png) | ![Seedcracking from trees](docs/images/crack.png) |


## Also in SSA

- **Map**: biomes, climates, noise, exact height, structure plans with /tp commands, distances, areas and biome sizes.
- **Strongholds**: eye count, height, broken portals (1.16 – 1.17) and full layout.
- **Seed Library**: keep your seeds with names, tags, notes, screenshots and mini-maps.
- **Customisation**: 40+ themes, 14 noise map palettes, and editors to make and share your own.

*Some conditions need a recent version of Minecraft: SSA greys out the ones your version can't use.*


## Download
- **Windows 10 / 11**: `SimpleSeedAnalyser-windows.zip` — unzip and run `SimpleSeedAnalyser.exe` (unsigned: *More info → Run anyway*).
- **Linux x86-64** (glibc 2.34+): `SimpleSeedAnalyser-linux-x86_64.tar.gz` — extract and run `./SimpleSeedAnalyser/SimpleSeedAnalyser`.
- CPU with AVX2. GPU optional: NVIDIA RTX 20 series or newer, driver 580+.

The changes of each version are listed in `Updates.txt`.


## License & Credits

### License
SimpleSeedAnalyser is free software under the **GNU General Public License v3** (see `LICENSE`): you can use, study, share and modify it; if you distribute a modified version, its source code must be published under the same license. Bundled third-party components keep their own licenses (see `THIRD_PARTY_LICENSES.txt`).

### Credits
SimpleSeedAnalyser stands on the shoulders of the Minecraft seedfinding community.

- **[Cubiomes](https://github.com/Cubitect/cubiomes)** by Cubitect (MIT) — the C library that powers biome generation, structure placement and noise sampling, compiled into SSA's engine. Terrain height uses the **[xpple fork](https://github.com/xpple/cubiomes)**.
- **[Cubiomes Viewer](https://github.com/Cubitect/cubiomes-viewer)** by Cubitect — the reference seedfinder that inspired SSA's condition system, area modes and noise overlays, and whose `.session` files SSA can import. SSA's code is written from scratch.
- **[12-eye](https://github.com/Gaider10/12-eye)** by Gaider10 — the stronghold piece simulator used to find exact portal rooms (CPU and GPU layout search).
- **[TreeCracker](https://github.com/Gaider10/TreeCracker)** / **PopulationCrr** by Gaider10, **[tree-cracker](https://github.com/Nel-S/tree-cracker)** by NelS and **[SeedCrackerX](https://github.com/19MisterX98/SeedcrackerX)** by 19MisterX98 — the methods that SSA's Crack tab follows (its code is written from scratch; full list in `THIRD_PARTY_LICENSES.txt`).
- **[seed-checker](https://github.com/jellejurre/seed-checker)** by jellejurre — runs the real Minecraft world generation to confirm results (broken portals, spawn checks). SSA ships a modified copy of its `SeedChunkGenerator.java` (`tools/checker/overrides`).
- **[Photon Shaders](https://github.com/sixthsurge/photon)** by SixthSurge — the shader pack the 3D view can render with (Settings → Shaders). Shipped unmodified and for free as `assets/shaderpacks/photon_v1.4.zip`, under its own license (included in the zip and in `THIRD_PARTY_LICENSES.txt`).
- **[Qt / PySide6](https://www.qt.io)** (LGPL-3.0), **NumPy**, **Pillow**, **python-zstandard**, **PyInstaller**.
- The **Minecraft seedfinding community** — for documenting the algorithms (LCG seeds, stronghold rings, biome noise) that make tools like SSA possible.
- Minecraft is a trademark of **Mojang Studios / Microsoft**. SSA is an unofficial third-party tool, not affiliated with them. The game data in `loot_tables/` (loot tables, structure templates) is Mojang's; textures are read from your own Minecraft installation, never shipped.

## Feedback
If you are encountering any issue, contact me via Discord: @zennith7402
Also looking for feedback to improve SSA by fixing bugs or adding new features, if you have any suggestion feel free to reach out to me.
Yes, SSA is VibeCoded, I do not deserve as much credit as other developpers for that reason but please don't let this fact discourage you from trying it and contact me for any issue that you may have with SSA.
