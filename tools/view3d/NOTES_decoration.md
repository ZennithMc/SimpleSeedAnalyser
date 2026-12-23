# 3D view — decoration engine notes (working notes, 21/11)

Sources: decompiled 26.2 client jar → /tmp/dec/srcfull (CFR, levelgen + valueproviders + FeatureSorter + ChunkGenerator).
Re-make: unzip jar 'net/minecraft/world/level/levelgen/*' etc into /tmp/dec/full, `java -jar /home/claude/cfr.jar <classes> --outputdir /tmp/dec/srcfull`.
Block dump: /tmp/bdump/BlockDump.java (javac/java 25 with /home/claude/mcsrv_26.2/cp.txt) → blocks262.tsv
  cols: state  flags  fluid  light  mapcolor  dampening
  flags: 1 air, 2 blocksMotion, 4 isSolid(legacy), 8 canBeReplaced, 16 has fluid, 32 canOcclude,
         64 sturdy UP, 128 full collision, 256 solidRender, 512 default state, 1024 sturdy DOWN, 2048 sturdy NORTH

Test worlds (seed 6969420): /home/claude/mcsrv_v3d (1.21.11, mc 32, port 25901) and /home/claude/mcsrv_v3d262 (26.2, port 25902)
  chunks 4x4 around each biome target: /tmp/v3d_chunks4.json (compare the inner 2x2: target..target+1)
  check: tools/view3d/check_biomes.py <world> /tmp/v3d_chunks.json
Surface-only score before decoration: 96.55 % (diffs = ores dirt/gravel, disks, icebergs, ice spikes, podzol...)

## ChunkGenerator.applyBiomeDecoration (26.2)
- WorldgenRandom(Xoroshiro).setDecorationSeed(worldSeed, minBlockX, minBlockZ):
  setSeed(seed); a = nextLong()|1; b = nextLong()|1; r = x*a + z*b ^ seed; setSeed(r)
- possibleBiomes = biomes of all sections (quart res, all y) of the 3x3 chunks, ∩ source biomes
- per step (11 GenerationStep.Decoration values): structures first (index 0..), then features:
  indices = sorted global indices (FeatureSorter list of that step) of features of possibleBiomes;
  setFeatureSeed(decoSeed, globalIndex, step) = setSeed(decoSeed + index + 10000*step); placeWithBiomeCheck(origin = chunk min x, minY, min z)
- WorldgenRandom.next(bits) = (int)(xoro.nextLong() >>> (64-bits)); nextInt(bound) Java-style (pow2: bound*next(31)>>31; else rejection next(31)%bound)
  nextFloat = next(24)*5.9604645E-8f; nextDouble = ((next(26)<<27)+next(27))*(double)1.110223E-16f; nextLong = (next(32)<<32)+next(32)
  nextIntBetweenInclusive(a,b) = nextInt(b-a+1)+a; nextInt(a,b) = a+nextInt(b-a)
- FeatureSorter: sources = overworld biomes in parameter-list order (reports/biome_parameters or dimension/overworld.json 1.18.2);
  featureIndex = first appearance; edges between consecutive features of each biome's flattened list;
  DFS over TreeMap keys ordered (step, featureIndex), successors TreeSet same order; postorder add; reverse; split per step.
- Placement: Java streams flatMap ⇒ depth-first: each modifier's getPositions computed eagerly when its input flows; feature placed per final position before the next.
- Feature.place(config, level...): only if level.ensureCanWrite(origin) (3x3 region, inside build height).
- Heightmaps (getHeight = top+1): WORLD_SURFACE(_WG) non-air; OCEAN_FLOOR(_WG) blocksMotion; MOTION_BLOCKING blocksMotion||fluid; MOTION_BLOCKING_NO_LEAVES that && !leaves.

## Trees (TreeFeature)
- order: trunkPlacer.getTreeHeight, foliagePlacer.foliageHeight, foliageRadius(trunkHeight), rootPlacer.getTrunkOrigin,
  bounds check, getMaxFreeTreeHeight (minimum_size), roots, placeTrunk, createFoliage per attachment (offset sampled per attachment), decorators.
- decorators get logs/leaves/roots = Java HashSet iteration order, then stable-sorted by Y. Emulate java.util.HashMap order
  (BlockPos.hashCode = (y + z*31)*31 + x; spread h^(h>>>16); table cap power of 2, resize at 0.75; split keeps order).
- 26.2 below_trunk_provider (rule based, default: if not #cannot_replace_below_tree_trunk → dirt); older: dirt_provider + force_dirt:
  setDirtAt: if forceDirt || !(isDirt && !grass_block && !mycelium) → set dirt (via trunkSetter: goes into logs set!)
- Mth.sin/cos use the 65536 table: SIN[(int)(v*10430.378f) & 65535] (float32).
- FancyTrunkPlacer: relativeY starts at height-5 (CFR shows it uninitialised).

## Status 21/11 (decoration engine written)
Files: blocks3d.py (block DB + Palette, states "minecraft:x[a=b]"), deco_core.py (JRand/LRand, HashSet order, providers,
predicates, placement, feature_order), deco.py (Decorator: biomes, survival, place_placed/configured, decorate),
deco_features.py (ore, scattered_ore, disk, simple_block, block_column, random_patch/flower, selectors, sequence,
freeze_top_layer, spike/ice_spike, blue_ice, ice_patch, seagrass, kelp, sea_pickle, spring, lake, bamboo, vines,
huge mushrooms, block_blob/forest_rock, vegetation_patch, waterlogged_vegetation_patch, fallen_tree, iceberg; skipped:
underground/other dims), deco_trees.py (all trunk/foliage placers, mangrove roots, decorators), deco_noise.py (noise providers).
loot_tables/blocks3d.json.gz (tools/view3d/build_blocks3d.py), world3d_<ver>.json.gz now has block_tags + biome_order.
World3D.chunk(cx, cz, freeze=False) for decoration (freeze_top_layer is a feature).
check: tools/view3d/check_deco.py <world> /tmp/v3d_chunks.json <mc> [biomes]  (decorates 4x4, compares inner 2x2)
Results 26.2 world: most biomes 99.9-100 %. Known: dark forest ≈82 % = chunk-order dependence (the server's
neighbour trees block ours → RNG shifts; not reproducible, the game itself is order dependent). Mushrooms: light
not computed at gen → only on mushroom_grow_block. eroded_badlands pillars (terrain) ~93 %.
TODO: underwater_magma, multiface_growth (glow lichen), coral_*, root_system (azalea), desert_well, block_pile,
26.3 (material rules + new feature types), perf (~0.4 s/chunk deco, 0.1 s terrain).
Far LOD: terrain.surface_grid_exact(mc, seed, x0, z0, w, h, step=1) ~8 µs/sample at step 1 (step>1 is slow!).

## Speed (22/11, p402)
- deco_core.Level is a dense window (b[y, z, x], h[6, z, x]) with per-chunk views; D.level(cx0, cz0, nx, nz).
- C (cubiomes_terrain/world3d_native.c, built into libterrain): w3_ore, w3_scattered_ore (ores write without
  heightmap updates, like the game's section writes), w3_fuzzy_cells, w3_biome (fuzzy biome from the level's
  quart window). SSA_W3_PY=1 forces the Python paths (same results).
- World3D.quart_tile / quart_box: 16x16-quart tiles cached (shared by terrain + decoration).
- Regions of 8x8 chunks, no terrain-only pass; far LOD tiles interleaved (4 per region).
- Measured (cloud, 1 core): region 8x8 ≈ 8 s → ~0.13 s per finished chunk (was ~0.7). Radius 8 + LOD 400: 152 s on
  1 worker (was 196 s for radius 3). Remaining per chunk: terrain ~35 ms (cubiomes box, underground C ×2,
  surface rules numpy, depths), deco ~34 ms (Python placement + randoms), mesh ~30 ms (main process).

## Speed (22/11, p403)
- Decoration VM in C (world3d_native.c w3_vm_place; compiler deco_vm.py): placed/configured features compiled to
  an int program (providers, predicates, placement modifiers, ores, patches, selectors, columns, water plants,
  springs, disks, vines, bamboo, survival rules); trees / lakes / icebergs / noise providers… call back into the
  Python features with the same random and the same arrays. Bitmaps over palette states (NBM 768 x CAP 16384).
  Verified block for block = pure Python (SSA_W3_PY=1) on 10 biome regions; check_deco unchanged (98.32 %).
- Terrain: biome_at_blocks in C (w3_biomes_at, corner fiddles cached), _depths in C (w3_depths), biome surface
  conditions short-cut on the chunk's unique biomes. Mesher light + vertex light/AO in C (w3_light, w3_vert_light,
  same results as numpy incl. np.roll wrap). LOD surface biomes: w3_quart_points (no full quart tiles).
- Iceberg: _sd_circle with radius 0 = Java float division (+inf), was a ZeroDivisionError aborting the chunk.
- Measured (cloud, 1 core): region 8x8 with meshes 11.4 s → 4.7–6.3 s (~0.08 s per finished chunk);
  LOD tile 128² 0.49 → 0.17 s. Remaining per region: terrain chunks ×144 (ring 2) ~2.8 s (cubiomes noise 0.7,
  quart tiles 0.5, surface rules 0.9), mesh 1.3 s, deco 0.6 s.

## Speed (22/11, p404)
- Trees in C (world3d_native.c tree_place: all 9 trunk placers, 11 foliage placers, mangrove roots, the 10
  decorators, HashSet order), vegetation patches (veg_patch), noise state providers + BIOME_INFO_NOISE (mcnoise
  Normal / PerlinSimplex in C, bit-identical), features that can't place anything skipped at top level, a whole
  chunk's features in one call (w3_vm_decorate). Python callbacks left: freeze_top_layer, icebergs, lakes,
  multiface, underwater magma, huge mushrooms, block blobs, fallen trees, springs (1.18), disks (1.18).
- Surface rules as a program (w3_surface; 2D noises / 3D noises / temperature / badlands bands filled from Python
  when the C side asks), the cells in C (w3_surface_cells), heightmaps in C (w3_heightmaps).
- Quart biome tiles in the game's order with the search hint (w3_quart_box_game): 3x faster, and closer to the
  server (590k quarts: 1302 differences instead of 1557, all in one ice-spikes tie area); check_deco 98.32 → 98.45 %.
- Meshes: cubes / water / lava (w3_mesh) and block models (w3_mesh_models) in C, byte-identical vertices; light
  layers that can't change are skipped.
- Jobs: bare terrain made once per chunk (terrain_job, blocks of 4x4 chunks, ~1.5 KB per chunk encoded) and given
  to the decoration jobs; regions of 4x4 when there are few; one process per core but one (RAM / 4 / 300 MB, ≤ 32).
- Measured (cloud, 1 core): region 8x8 with meshes ~2.2–2.6 s making its own terrain, ~1.9 s with the terrain given
  (dark forest; was 11.4 s at p402); terrain 9.5 ms per chunk; decoration ~3 ms per chunk.
- Checks: tools in /tmp/vmt (batch.sh: SSA_W3_NOVM=1 vs VM on 4x4 regions, firstdiff.py, treecmp.py, mcmp2.py);
  SSA_W3_NOVM=1 = Python features with the C helpers (same biomes), SSA_W3_PY=1 = all Python (cubiomes biome box:
  can differ on exact biome ties).

## Looks (26/11, p406)
- Far terrain from the real blocks (world3d_native.c w3_lod_mesh): decorated regions of 8x8 chunks (region_job
  lod>0) meshed as columns of up to 4 vertical runs (canopies, trunks, ground) by cells of 1 / 2 / 4 / 8 blocks
  with the distance (the highest column stands for the cell), sides banded top block / 3 below / deeper, corner AO
  from the neighbours' heights; trees, snow, sand, water seen at a distance. Detail mask: 255 detailed chunk, 128
  far terrain (hides the far terrain under detailed chunks and the coarse tiles under both). Leaf litter left out
  (its texture has holes and only the column's top is drawn). The coarse tiles beyond (lod_job) as before.
- Renderer (qtui/view3d_gl.py, view3d_shaders.py): cascaded shadow maps (3 cascades of 40 / 150 / 600 blocks,
  2048 or 4096), exponential height fog, Rayleigh + Mie + ozone sky, screen-space reflections on water (wave
  octaves fade with the pixel footprint: no sparkle far away), SSAO from the depth, FXAA, ACES + grading.
- Graphics options (qtui/view3d_options.py, "Graphics…" in the 3D window; QSettings view3d/…): presets Low /
  Medium / High / Ultra; detail radius, far terrain, horizon and far detail (cells of 1 block out to 128 / 256 /
  384 blocks) — "Apply distances" generates the view again around the camera, keeping the terrain made; shadows
  off … ultra, water reflections, ambient occlusion, FXAA, bloom, clouds applied at once; FOV, fog, exposure,
  contrast, saturation sliders.

## Controls and frame rate (27/11, p407)
- Options like the game's (qtui/view3d_options.py, tabs Video / Quality / Controls): distances in chunks (render
  distance, distant terrain, horizon; keys still in blocks), max framerate 30–260 / Unlimited (1 ms precise timer,
  frames paced at 1 / max_fps), VSync (the window's swap interval, set through the default format when the native
  window is made: applies when the view opens). First launch = Low, 60 fps, VSync.
- Flight like creative mode (View3DGL._fly): forward / sideways along the ground (or where you look), Space /
  Shift, sprint × 2.5, speed eased in and out (smooth), 1–2000 blocks/s (wheel, saved). Key bindings (W A S D or
  Z Q S D on French / Belgian keyboards, arrows always), auto-repeat ignored (Windows repeated press + release
  while a key was held: the jerky movement). Mouse captured on click (Esc gives it back) or drag.
- Smoothness: worker processes started from a thread (submitting started them one by one in the interface's
  thread) and below normal priority; GPU uploads ~4 ms per frame, the detail mask set when a chunk is on the GPU;
  detailed chunks drawn by 4 x 4, horizon tiles merged by 4 x 4 and distant regions by 2 x 2 once complete
  (546 → ~60 draws for the same scene); uniform locations looked up once (Python per frame ~40 → ~3 ms); the outer
  shadow cascades rendered every 2nd / 4th frame (moved with the camera between).

## Settings window, full screen, distant grain (27/11, p408)
- Settings (was "Graphics…"): SSA's Settings look (qtui/settings_dialog SettingsNav / SetGroup / SettingRow /
  Switch), pages Display (preset, fullscreen, max framerate, VSync, FOV), World (distances in chunks + "Apply
  distances" in the bottom bar), Lighting, Colours, Controls (mouse sensitivity first, look mode, flying), Keys.
- Full screen: F11, the bar's button or Settings (kept); in full screen the bar hides while the mouse looks
  around; Esc gives the mouse back, a second Esc leaves the full screen.
- Distant grain: block textures trilinear when minified (mag stays nearest: sharp pixels up close), anisotropy 16,
  transparent texels filled with the texture's average colour; cut-out textures (leaves) close up with their
  average colour on the far terrain and beyond ~56-104 blocks (pixel-sized holes were the grain of forests);
  SSAO fades out from 40 to 120 blocks (its per-pixel noise); far terrain: under a canopy's top the side band
  stays leaves (birch trunks made white streaks).
- Start: the jar / models / tints and the worker processes are made in a thread (no freeze at opening); the
  texture array grows by 256 layers and only new layers are sent (it was stacked every frame under the models'
  lock). Measured in the cloud (no drawing): longest pause of the interface 111 ms during the whole loading.
- Bug (p407): the meshes waiting for the GPU were a list swapped by the drawing thread while the meshing thread
  appended to it: a mesh could be lost (a hole, or the horizon's water over a lost region). Now a deque.

## p409 (27/11)
- Bug (p408): the first frames, drawn while the textures load in the background, sent a placeholder as layer 0;
  when the models came, only the layers after it were sent, so stone (layer 0) stayed empty: black far away
  (filled with its "average colour" = black), invisible up close (seeing into the caves: the pale blobs). The
  texture array is sent again whole when the models object changes.
- No bar under the view any more: Esc opens Settings (like the game's pause menu; Esc again or "Back to the view"
  goes back and takes the mouse again), a small overlay in the corner (speed, fps, progress, hints; F3), F2
  screenshot, F11 fullscreen; time of day in Settings → Lighting → Sky (saved).

## p410 (27/11)
- Clouds: their own pass after the water, before the tone mapping (CLOUD_FS): the slab 190–262 marched from the
  camera to the terrain's depth, blended as colour + scene × transmittance — seen in front of the mountains, from
  above and from inside (they were only drawn in the sky behind everything: none when looking down from high up).
  The blend function goes back to (ONE, ZERO) after it: Qt composes the widget with the context's blend state
  (left as is, the whole picture came out washed white).
- The world follows the camera ("Generate as you move", Settings → World, on by default): every 0.4 s, once the
  camera is 24+ blocks from the last centre, the jobs are worked out again around it — only what is missing
  (_have: made or on its way), distant regions made again with finer cells when closer; what is far behind
  leaves the GPU (_unload). The detail mask moves with the camera (set_mask_org) and is rebuilt from each chunk's
  marks (a chunk dropped takes its part with it). Results that come back after the camera left are dropped.
- Far terrain: at a tile's edge the side goes 2 cells + 2 blocks below the neighbour (a skirt): no crack between
  tiles of different cell sizes (the sun shone through: dotted orange lines at sunset).

## p411 (27/11) — real shader packs (Photon shipped)
- Settings → Shaders: Off / Photon / Other (a .zip of the user's); "Apply now" opens the view again (a pack
  needs a 4.5 compatibility context) at the same camera. Photon v1.4 (SixthSurge) ships unmodified in
  assets/shaderpacks, credited in README, THIRD_PARTY_LICENSES (its LICENSE text) and the Shaders page.
- shaderpack.py (no Qt): reads the pack (zip or folder), options / #define overrides, #include, the
  shaders.properties preprocessor, block.properties → mc_Entity ids (a token with states names the plain block
  only for default-looking states: redstone_ore:lit=true no longer makes every ore glow; other mods' namespaces
  skipped), custom uniforms (OptiFine expression language, smooth()), RENDERTARGETS / consts / work groups.
- qtui/view3d_pack.py: the OptiFine / Iris pipeline over SSA's chunks: shadow → prepare → gbuffers (terrain)
  → deferred (+ compute) → gbuffers_water → composite → final, colortex ping-pong + flip.<prog>, formats / clears /
  sizes / mipmaps from the pack, custom textures (raw 3D .dat, png, minecraft: from the jar), the vanilla
  uniforms (Iris shadow matrices, celestial angle, sunPosition…), the biome / category / precipitation
  constants (CAT_*, PPT_*, BIOME_*) for custom uniforms; vertices in the fixed-function layout + at_tangent,
  mc_Entity, mc_midTexCoord, at_midBlock; atlas of 64×64 tiles.
- Bugs found with Photon: clear colours parsed "vec4(…)" as 4,0,0,0 (a red translucent layer over everything);
  CAT_* / BIOME_* unknown = 0 (every biome at once, fog of all of them); the shadow modelview used the shadow
  angle where Iris uses the sky angle (90° off: shadows everywhere); sampler2DShadow needs the depth comparison
  on the texture, plain sampler2D the raw depth (set per program at binding).
- Tests (cloud, llvmpipe): SSA_PACK_SHOW=<buffer>, SSA_PACK_SCALE, SSA_PACK_UNPACK=<channel> (16-bit split),
  SSA_PACK_PROBE="x,y;…" (texel values, needs PyOpenGL), SSA_PACK_STOP=<program> (pipeline up to it),
  SSA_PACK_OPTS="NAME=0,…" (pack options). llvmpipe has 32 KB of shared memory: Photon's deferred4_a (sky SH)
  doesn't link there and is retried with SH_SKYLIGHT off (a real GPU keeps it). ~1 s a frame at 960×540 on CPU.

## p412 (27/11) — whole-column accuracy, the server's decoration order, structures
- Measured on the 26.2 check world, every block from y -64 (FULL=1), mc 34 (26.2 data; the old runs used 32).
- Ore veins (OreVeinifier: copper + granite, iron + tuff, raw blocks): world3d._ore_veins, interpolated
  vein_toggle / vein_a / vein_b over the 4×8×4 cells, vein_gap per block, the "minecraft:ore" positional random;
  only on the default block (the surface rules skip them).
- Underground features (deco_cave.py, from the 26.2 code): sculk patches (SculkSpreader, worldgen settings, sculk
  veins = MultifaceSpreader), glow lichen (multiface_growth), dungeons (monster_room, chest facing), geodes
  (legacy-random NormalNoise), dripstone clusters / pointed / large (speleothem*), rooted azaleas (root_system),
  underwater magma, desert wells, corals (tree / claw / mushroom, the tags' order from the jar), block piles.
- Exact sturdy faces and rotations of every state: loot_tables/blockrot.json.gz (RotDump.java, build_blockrot.py).
- Carvers no longer replace what the surface rules made non-replaceable (bedrock: the lava at y -61 / -62).
- check_deco: flowing fluids / bubble columns / fallen gravel are the server's ticks, not generation (compared as
  air / water); SIZE=n compares n × n chunks; STRUCT_JAR=<jar> adds the structures.
- The order: tools/view3d/decoagent (Java agent) logs the server's decoration order (one worker thread: strictly one
  chunk at a time). With that order (ORDER=log:…): dark forest 96.5 → 100 %, stony / jagged peaks, snowy slopes,
  meadow, grove 100 %. The game itself is order dependent (a player's path changes trees, sculk, dripstone): the 3D
  view decorates outward from where it was opened (world3d_jobs.deco_order), as the game around a player.
- Structures (struct3d.py): templates from the jar (palette order: full / other / block entities, by y x z),
  processors (rule, block_rot, gravity, jigsaw_replacement, block_ignore, protected_blocks, lava_submerged,
  block_age), StructureTemplate.placeInWorld (rotation / mirror, waterlogging, loot-seed draws), the jigsaw pieces
  (single / legacy / feature / list), StructureStart.placeInChunk, ChunkGenerator.applyBiomeDecoration (the
  structures of a step first, setFeatureSeed(seed, index in the alphabetical structure list, step)), the
  Beardifier in the terrain (cave118.c cv_chunk_both_ex). Villages + outposts: 36 village chunks 99.95 % (the rest:
  ore order), outpost blocks exact. Mineshafts (struct3d_legacy.py: StructurePiece helpers + MineshaftPieces):
  dark forest 100 %, stony shore 99.96 %, gravelly hills 99.8 %. 26.2 / 26.3 only for now (STRUCT_MC).
- Results (all 24 biomes, whole columns, server order + structures): 99.31 %, 14 biomes at 100.00 %. Left: the
  ancient city (wooded badlands 91.5 %), eroded badlands surface, mangrove / bamboo jungle border, swamp dripstone,
  icebergs, buried treasure.

## p413 (27/11) — template structures, scattered features, surface extensions, carvers
- struct3d_tpl.py: shipwrecks (beached height: the first chunk decorated draws it), ocean ruins (+ clusters, the
  CappedProcessor's suspicious sand: processors may evaluate the whole piece, then finalizeProcessing), igloos (+ lab),
  ruined portals (netherrack spread, drips, vines, leaves; placed whole by the chunk of its centre), buried treasure.
  The starts: cubiomes placement (no biome check), then the structure set (one structure, or its weighted random
  order; the first whose biome tag holds the biome at its generation point wins).
  Heights: getFirstOccupiedHeight = the top block's y (getBaseHeight − 1) — SinglePieceStructure rejects
  getLowestY < 63 (an ocean at 62: no pyramid). The WG heightmaps are frozen after the carvers (features update the
  final ones only): structure heights from WG are order independent.
- struct3d_scattered.py: desert pyramid (+ afterPlace: suspicious sand, the cellar's region random =
  WorldGenRegion.getRandom), jungle temple, swamp hut — java2py_pieces.py pass over the decompiled pieces.
- Results (server 26.2, server order, MARGIN=2): 8 template areas 99.99 %, 2 pyramids 100 %, 2 huts 99.9 %.
- Surface: startingHeight = WORLD_SURFACE_WG top + 1 (was + 2: eroded badlands pillars lost → 94 → 99.98 %);
  frozenOceanExtension down to the context's min surface level (through the floor); the carvers carve the
  extensions' blocks too (cv_chunk_both_ex2 gives every cell a carver reached: icebergs / pillars cut) → frozen
  ocean areas 98.8 → 100 %.
- check_deco: MARGIN=2 (with 1 the edge chunks miss trees from outside: dark forest "82 %" was that).
- decoagent ",features": logs every feature placed with the random's state (to find where randoms part).
- Left: jungle trees (~6 % in jungles), lush caves (clay / moss patch depths), sculk speed (Python), mangrove /
  bamboo border, ancient city / trial chambers / trail ruins, monuments, mansions, strongholds.

## p414 (27/11) — tree shape updates, exact HashSet, gaussian carry, lush caves
- TreeFeature's end: updateLeaves (BFS over logs / leaves in the box, leaf distances written) and
  StructureTemplate.updateShapeAtEdge in DiscreteVoxelShape.forAllFaces order (Z faces, then Y, then X): vines with
  no supported face → air, double plants losing a half, vegetation that can't survive breaks (deco_trees
  update_leaves_and_edges; C: world3d_native.c tr_edges / ed_update).
- java.util.HashSet<BlockPos> order: the exact HashMap (treeify past 8 per bin, resize first under 64, red-black
  trees, moveRootToFront, split / untreeify) — deco_core.JHashSet, C jhs_order (w3_hashset_order). The bucket-sort
  model was wrong on dense boxes (12 / 180 test cases); now 180 / 180 = Java.
- The decoration WorldgenRandom (one per chunk) never resets its gaussian: WorldgenRandom.setSeed only reseeds the
  wrapped source, nextGaussian is LegacyRandomSource's own MarsagliaPolarGaussian → the cached nextNextGaussian goes
  from feature to feature through the chunk (pure Python did it; the VM lost it on every Python feature / callback →
  dripstone clusters parted: 5236 blocks on one 4×4 area). DecoVM.decorate(…, rnd) shares the chunk's random.
- C survives(): b1 = (rule >> 8) & 0xFFF (snow packs a third bitmap at bit 20: the tree edge update crashed on snow).
- matching_fluids "minecraft:empty" = no fluid (melon patches never placed); monster_room: the spawner's
  nextInt(4) (MOBS); small dripleaf / spore blossom survival rules.
- VM ≡ pure Python block for block on 12 areas (seeds 12345, 6969420, 4242, 777, 99).
- tools/view3d/featcmp.py: the server's ",features" log vs ours, chunk by chunk (first feature that parts).

## p415 (27/11) — ancient cities, trial chambers, trail ruins
- struct3d.JIGSAW_EXTRA: the jigsaw structures with their own data (the loot layouts: ancient_city_loot,
  jigsaw_extra) placed by JigsawPlacer with their gen's processors; terrain adaptation from the jar's structure
  JSON (beard_box / encapsulate / bury → the Beardifier), liquid_settings ignore_waterlogging (trial chambers:
  Settings.waterlog off). 26.2+ (SSA_W3_NOEXTRA=1 turns them off).
- Results (server order, whole columns): igloo area over an ancient city 88.15 → 100 %, ocean ruin over trial
  chambers 87.66 → 99.99 %, wooded badlands (ancient city) 91.5 → 99.99 %; 24 biomes 99.38 → 99.93 %.
- Left: lush caves clay / moss under the oceans (seed 12345: 97.4–99.5 %), sulfur caves (26.2 cinnabar / sulfur
  bands, a 3D biome border), mangrove / bamboo border (98.3 %), swamp dripstone.

## p416 (27/11) — sulfur caves, mangroves, fossils
- Surface rules at any depth: a top-level biome rule with no depth condition under it (26.2 sulfur caves: cinnabar /
  sulfur bands by a 3D noise in the whole biome) → the chunks holding that biome evaluate every stone cell (World3D.
  _deep_biomes / _has_deep; the others keep the 64-block window). Jungle over sulfur caves 99.29 → 99.96 %.
- UpwardsBranchingTrunkPlacer overrides validTreePos (+ can_grow_through), and TrunkPlacer.isFree calls it: the
  mangroves' free-height test passes through roots, mud, moss carpets, vines, propagules (Tree.is_free / C tr_free).
  Mangrove swamp 98.3 → 99.9 % (24-biome suite: 100 %).
- FossilFeature (deco_features.fossil): rotation, template, the lowest OCEAN_FLOOR_WG of the footprint − 15…24,
  empty corners, fossil + overlay with the feature's random (StructurePlaceSettings.setRandom). Needs the jar
  (StructWorld); getRandomPalette always draws (nextInt(size)). Desert pyramid area 99.94 → 100 %.
- potent_sulfur: no survival rule (full block).
- Tests: fresh server worlds with ",features" (tools/servercheck/srv.py generate): /home/claude/mcsrv_vil262f
  (seed 12345, lush caves under oceans) and mcsrv_v3d262f (6969420: mangrove, swamp, jungle over sulfur caves,
  stony shore). featcmp with a wider margin (N 4, M 5) when the server decorated a ring around the requested chunks.
- Results (server order, whole columns): 24 biomes 99.99 %, structures / jungles 100 %, lush caves 99.3–99.9 %.

## p417 (27/11) — older versions (crash in the 3D view)
- Ed's console: KeyError 'base_block' / 'replaceable_blocks' (dripstone before 26.2). 1.17 – 26.1's DripstoneCluster /
  PointedDripstone / LargeDripstone are 26.2's speleothem code with dripstone_block, pointed_dripstone,
  #dripstone_replaceable_blocks built in and other key names (26.1 vs 26.2 bytecode) → deco_cave._speleo_cfg maps
  them (same object per config: the caches are keyed by id). root_system: level_test_distance / max_level_deviation
  are 26.2+ (absent: no test). 1.18.2: leave_vine without probability draws nextInt(4) == 0 (the tree goes to
  Python), glow_lichen = multiface_growth with glow lichen.
- Smoke test every version (tools: /tmp/smoke.py, 24 biomes): no error left; VM ≡ Python on 1.18.2 / 1.19.4 /
  1.21.11 areas. 1.21.11 server (mcsrv_v3d, no order log): 99.05 %. 1.18.2 server (new world mcsrv_118c, seed
  12345): 94.8 % — the terrain (aquifers / carvers under the oceans, noise caves) and no mineshafts: to look at.

## p422 (28/11) — 3D view: the detail where the camera goes, faster jobs
- Scheduling (qtui/view3d.py): the generation aims where the camera is going (speed × 1.2 s ahead, at most ¾ of
  the detail radius), re-ordered every 0.25 s once it moved 12 blocks (was 0.4 s / 24); priorities from the camera
  itself, what is ahead first (behind up to 1.8 × its distance); jobs not started yet are cancelled and queued
  again in the new order; distant regions wait as detailed ones 1.4 × as far; above 40 blocks/s all the detail
  before any distant terrain / horizon tile. The deco / far keys were in different units (chunks⁴ / 256 vs
  chunks²): fixed. GPU uploads (view3d_gl._Pending): detail first, then distant terrain, then horizon (was FIFO).
- Simulation (/tmp/hud/sim.py: 23 workers, job costs measured here): chunks under / just ahead of the camera not
  detailed while flying: 120 b/s 19 → 0 %, 200 b/s 92 → 29 %.
- monster_room: the room test (floor / ceiling solid, 1 – 5 openings) on the level array with numpy (identical on
  200 000 random boxes), module-level flag imports (a function-level import costs through PySide's import hook in
  the workers): a 4 × 4 region job 0.78 → 0.51 s (−35 %).
- Levels of the view: horizon tiles (heights every 4 blocks, biome colours, no trees) → distant terrain from the
  real decorated blocks (columns, cells of 1 / 2 / 4 / 8 blocks with the distance) → full detail.

## p423 (28/11) — older versions: sinkholes, 1.18.2 caves, structures from 1.19.4
- Sinkholes (|weirdness| ~1.8, Ed's seed 1417215765371847248 at 9944296 -9654740): dry pits down to lava in 1.19.2,
  deep lakes afterwards. cave118.c: (1) the preliminary surface (NoiseChunk.preliminarySurfaceLevel) is
  Integer.MAX_VALUE when no cell passes the threshold in 1.18.2 – 1.21.5 (servers; 1.21.6 assumed, no jar; 1.21.11
  / 26.1: the bottom), + 8 wraps negative → the aquifer takes the lava status; the skipSamplingAboveY shortcut is
  off in that case (SINK_MAX_MC, env CV_SINKMC to test). (2) 1.18.2 / 1.19.2 Aquifer SURFACE_SAMPLING_OFFSETS
  have the chunk itself 8th (1.19.3+: first): OFF_OLD. Server 5 × 5 chunks (tools: /tmp/gensink.py, /tmp/sinkcmp.py,
  3 × 3 compared): 1.19.2 100 %, 1.19.4 99.78, 1.21.4 96.95 → 99.76, 1.21.5 96.98 → 99.79, 1.21.11 / 26.1 99.94.
- 1.18.2 has no #overworld_carver_replaceables tag (WorldCarver's code holds the set): world3d uses 1.19.2's.
  Caves 97.09 → 99.22 %.
- Structures (struct3d / world3d_jobs.STRUCT_MC) from 1.19.4 (the jar has the worldgen JSON; registry order
  alphabetical). 1.18.2 / 1.19.2: not yet (no JSON, registry order in code).
- check_deco: minecraft:grass → short_grass (1.20.3 rename) on the server side.
- 14-biome check worlds (seed 6969420, MARGIN=2, whole columns, no order log, the version's jar):
  1.18.2 99.22, 1.19.2 98.40 (no structures: wooded badlands ancient city 91.7), 1.19.4 99.15, 1.20.6 99.20,
  1.21.1 99.39, 1.21.4 99.33, 1.21.5 99.45, 1.21.11 99.35, 26.1 99.44 (were ~98.4 without structures).
  26.2 suite (24 biomes, server order): 99.99 % unchanged.
- Left in older versions: ice spikes (≤ 1.21.11), eroded badlands terracotta (≤ 1.21.11), geodes in 1.18 / 1.19.2
  (budding ↔ block), ores granite ↔ diorite, swamp dripstone, dark forest / pine taiga / mangrove (no server order).

## p424 (28/11) — older versions: structures 1.18.2 / 1.19.2, server order, version code paths (bytecode)
- Structures in every version (world3d_jobs.STRUCT_MC 22 – 35): loot_tables/structures3d.json.gz
  (tools/view3d/build_struct3d_data.py from the data generator) holds per version the step groups in the order
  applyBiomeDecoration numbers them (1.18.2: Registry.STRUCTURE_FEATURE, one index per StructureFeature — its
  configured features together; 1.19.2: BuiltinStructures order, read in the bytecode; 1.19.3+: alphabetical),
  the structures' JSON (1.18.2: 1.19.2's), the biome tags and the processor lists (fossils: 1.18 / 1.19.2 jars have
  none). struct3d.Jar(path, mc) reads them first: the jar the view uses (the nearest installed) only gives templates.
  Desert pyramid cellar + suspicious sand, ocean ruins' suspicious sand / gravel: 1.20+ only (lv.struct_mc).
- decoagent for obfuscated servers: cls= / m= / sig= (the class with "Feature placement"), the chunk position by
  the method printing "[x, z]"; runs 1.18.2 – 1.21.11 servers on Java 25 (README.txt has the names).
  Order worlds: /home/claude/mcsrv_ord_<v> (14 biomes, seed 6969420, -Dmax.bg.threads=1; /tmp/stv/mkord.py).
- Found with the server order (bytecode of each version):
  * LakeFeature: origin.below(4) up to 1.21.11; offset(-8, -4, -8) from 26.1 → lakes 8 blocks off before 26.1.
  * IceSpikeFeature (≤ 1.21.11): replaces #dirt (Feature.isDirt), not only dirt. 1.18 IcePatchFeature = BaseDisk-
    Feature (no water test: it never placed).
  * GeodeFeature 1.18 / 1.19.2: Mth.fastInvSqrt (1.19.3+: 1 / sqrt) → budding / block swaps.
  * DarkOakTrunkPlacer ≤ 1.21.3: the branches' foliage attachments around the leaning top (trunk type 10 in C).
  * AlterGroundDecorator ≤ 1.21.11: the first #dirt from 2 above to 3 below gets provider.getState(the circle point)
    (podzol under old-growth pines was put on the surface above).
  * PlaceOnGroundDecorator 1.21.5: no heightmap test (1.21.11 has it; 1.21.6 assumed with it).
  * RootSystemFeature: the WORLD_SURFACE test is 26.2+ only.
- 14 biomes, server order, whole columns, structures (the version's jar): 1.18.2 99.84, 1.19.2 99.97, 1.19.4 99.84,
  1.20.6 / 1.21.1 / 1.21.4 / 1.21.5 / 1.21.11 / 26.1 100.00 %; 26.2 suite (24 biomes) 99.99 %. VM ≡ Python.
  Without the server order (the view's own order): 1.18.2 99.41 … 26.1 99.44 (dense forests, sculk, ore blobs).
- Structure areas (villages, outposts, pyramids, temples, huts, igloos, wrecks, ruins, portals, treasures, ancient
  cities; /tmp/stv/spec*.json, no server order): 1.18.2 / 1.19.2 / 1.19.4 99.8 – 99.99 % (jungle temples ~96: the
  jungle trees' order).
- Left: 1.18.2 glow lichen (MultifaceBlock.DIRECTIONS is shuffled in place: the server's whole history),
  1.18.2 / 1.19.4 bamboo jungle next to the mangroves (~2 % of that area), a gravel blob in water ≤ 1.19.4, ocean
  monuments, mansions, strongholds (not placed in any version yet).

## p425 (28/11) — strongholds and woodland mansions in the 3D view (1.18.2 → 26.3)
- struct3d_stronghold.py: the pieces of stronghold_eyes (its generator: _generate_full_bfs + moveBelowSeaLevel,
  door types, crossing types, five-crossing / straight openings), postProcess of the 12 piece types transcribed from
  StrongholdPieces (26.2; same code since 1.18): SmoothStoneSelector, small doors, chests (one nextLong each),
  the portal room's 12 eyes (nextFloat > 0.9) + the end portal, the spawner. Positions: cubiomes find_strongholds,
  rings as far as needed. Step: their own (STRONGHOLDS) in 1.18.2, SURFACE_STRUCTURES from 1.19 (the JSON) —
  deco.py now places structures before step 5 too. Terrain: the pieces are "bury" rigids of the Beardifier.
- Woodland mansions (struct3d_tpl.MansionPiece): mansion_loot's layout (MansionGrid + placer, validated for the
  loot), woodland_mansion/<room> templates, structure blocks ignored, "Chest…" markers → chests (facing turned by
  the rotation), WoodlandMansionStructure.afterPlace (cobblestone under the pieces), biome at the start point.
- Server order worlds (/home/claude/mcsrv_shord_<v>, mcsrv_mnord_<v>; /tmp/stv/spec_sh.json, spec_mn.json):
  stronghold (110 pieces, 81 chunks) 26.2 / 1.21.4 / 1.19.2 100.00 %, 1.18.2 99.99 % (glow lichen);
  mansion area (36 chunks): no structure block wrong in 26.2 / 1.19.2 / 1.18.2 (99.14 / 99.88 / 99.60 %: the
  dark forest at the window's edge, lush caves). 26.2 suite 99.99 % unchanged.
- Left: ocean monuments.

## p426 (28/11) — ocean monuments (1.18.2 → 26.3): every structure of the overworld is placed now
- struct3d_monument.py: OceanMonumentPieces generated from the decompiled 26.2 code (conversion + control flow by
  hand): the room graph (75 rooms, source / core rooms, the shuffle and the opening removal with findSource), the
  7 fitters, the wings (structure random's nextInt()), every room's postProcess (water boxes, floors, lamps, gold
  core, sponges and centre pillars with the decoration random). Start: setLargeFeatureSeed of the chunk, a
  horizontal direction, the building at the chunk's corner − 29; cubiomes' viability (surrounding ocean biomes).
  Family "monuments" of struct3d_tpl (step SURFACE_STRUCTURES). Elder guardians: entities, not placed.
- Server, server order (/home/claude/mcsrv_moord_<v>, /tmp/stv/spec_mo.json, the whole monument, 16 chunks):
  26.2 100.00 %, 1.19.2 100.00 %, 1.18.2 99.99 % (seagrass, glow lichen). 26.2 suite 99.99 % unchanged.

## p427 (03/12) — 26.3 with its own data (Dappled Forest, poplars, camps…): cubiomes MC 35 → world3d_26.3
- 26.3 rewrote worldgen as data: world3d_263.adapt reads world3d_26.3.json.gz into 26.2's form (feature records →
  {type, config}, {"id"} block states, NormalNoise parameters, the overworld material rules → one surface rule; the
  named block state providers kept as block_state_providers). The 26.3 semantics are in the code (mc ≥ 35 or the
  new type names), 26.2 and older unchanged:
  - ores: rule tests any_of / all_of / not / height_match (a height-tested target becomes two C targets, kinds 2/3);
  - providers: names, block states, simple / weighted / randomized_int, rule_based (a rule whose provider gives
    nothing falls through), rotated (6 directions, axis + facing), random_block, copy_properties, the noise
    providers on 26.3's float NormalNoise (deco_noise.Normal263);
  - placements: offset (3 IntProviders), random_chance, randomly_selected, cuboid; predicate volume_match;
  - features: template, overlay (desert wells, sulfur springs), simple_block's double plants in their own fluid
    (tall seagrass), sculk_patch without its catalyst (a sequence now) and cursors kept within 12 blocks;
  - trees: poplar trunk / foliage placers, shelf mushroom decorator; red shrub survival (both paths);
  - terrain: ore veins on y [-64, 57) noises, half-open bands, under the bedrock floor; carvers carve every block
    but #uncarvable; the sulfur caves' bands found in the nested "underground" rule (whole-depth evaluation);
  - structures: the 18 abandoned camps (jigsaw, beard_thin, cubiomes Abandoned_Camp); capped processor (trail
    ruins' archaeology).
- Fix for every version: the carvers' block table was not rebuilt when the palette grew (new states uncarvable).
- Server worlds (26.3, seed 6969420, 52 overworld biomes, /home/claude/mcsrv_all_26.3, spec263all.json), MARGIN=4
  (the server decorates 2 rings beyond the requested chunks): all 99.96 %, 44 of 52 biomes 100.00 % (dappled
  forest included), 5 at 99.97–99.99 %; left: pale garden 99.42 % (a pale moss patch's order), jagged peaks 99.85 %
  (a cave), forest 99.21 % / sparse jungle 99.89 % (their test areas touch others'), brown mushrooms under canopies
  (light at generation). 26.2 suite (20 biomes) 99.98 % — the same as before this patch. 26.3 drawn with 26.2's
  data (the former mapping, SSA_W3_26_3_AS_26_2=1): 82.9 % in the dappled forest.
- decoagent: option "trace" logs the trunk / foliage placers and tree decorators (T lines) and PlaceOnGround's tries;
  featcmp skips 26.3's Reference / Direct holder wrappers.

## p428 (03/12) — faster start of the 3D view
- Measured (cloud, cold worker): before its first block, each worker lost 2–3 s, ~2.3 s of it recomputing the
  trial chambers' layouts near the start in Python (0.35–0.66 s each; every worker did the same ones).
- Trial chambers' jigsaw in C: jigsaw_engine.c ssa_jig_generate2 (start Y drawn uniformly first, no projection,
  dimension padding; ssa_jig_generate unchanged), jigsaw_extra.layout calls it (hmode 0); an older library falls back
  to Python. 500 random (seed, version, chunk) cases, 124 k pieces: identical to Python; ~88 × faster. The map's
  trial chamber plans use it too.
- Workers start while the block models / textures load (before: after), and world3d_jobs.warm gets each one ready
  (world data, structures around the start, block models, the start chunk decorated once without structures —
  a mineshaft piece remembers its spider spawner): regions identical with / without warm (26.3, 26.2, 1.18.2).
- Distant regions under the detailed area are ordered by the part the detail does not cover (they were made first,
  as distant regions, while the detail waited); the first jobs are ordered from the camera and its facing.
- Console: "3D view opened: textures … · workers ready … · detail under the camera … · everything …".
- Cloud, 2 workers (llvmpipe drawing on the same 2 cores): first terrain 11.6 → 6.3 s, first detailed region
  41.8 → 19.4 s (Low preset), detail under the camera 12 s for radius 2.

## p429 (04/12) — the opening report, a fuller warm-up
- Ed's PC (23 workers, radius 8, far 256, horizon 512): textures 0.1 s · workers ready 4.5 s · detail under the camera
  11.3 s · everything 35.7 s. The scheduler alone (fake pool, cloud job times, 23 workers): 1.7 s / 3.7 s after the
  workers are ready — so the time goes in the jobs or between them, to be read from the new line.
- Jobs run through world3d_jobs.timed (time in the worker); the view prints a second line, "3D view details": per
  kind count × mean time in a worker, workers busy %, mean wait queued / back to the view, the view side's meshing
  time and longest wait.
- warm also fills the structures' caches around the start (template starts, mineshafts, strongholds; nothing placed)
  and meshes the start chunk (block models baked): first decorated region after warm-up 1.9 → 1.0 s (cloud);
  regions identical with / without warm-up.

## p430 (04/12) — the hot Python features in C, the first region in quarters
- Ed's details line (23 workers, radius 8): deco 127 × 2.14 s · far 38 × 4.10 s · lod 108 × 0.13 s · ter 218 × 0.35 s,
  workers busy 82 %: the time is the decoration itself. Measured per 4 × 4 region (cloud): 35–45 % in Python features;
  under mountains the deep dark's sculk_patch alone took ~4 s per region.
- In the C VM (deco_vm compiles them; world3d_native.c runs them), each line for line from deco_cave / deco_trees:
  - multiface_growth (glow lichen; and the sculk vein's growth with its spreader rules): CF_MULTIFACE;
  - sculk_patch (SculkSpreader at generation: cursors, charge, veins, growths, 26.2 and 26.3 rules): CF_SCULK;
  - 26.3 poplar trunk (TT_POPLAR) / foliage (FT_POPLAR, replaceLeavesWithLog) and the shelf mushroom decorator
    (DK_SHELF) — the Dappled Forest's trees.
  New per-state tables: sturdy6 (blocks3d.sturdy_mask), mface (a multiface state's faces | waterlogged << 6).
- VM ≡ Python block for block (stv/vmpy.py, 4 × 4 decorated chunks): 48 areas — 26.3 (26 biomes incl. frozen / jagged /
  stony peaks, snowy slopes, grove, meadow: deep dark), 26.2, 1.19.4, 1.18.2.
- Per region (cloud): frozen peaks ~4 s → 0.7 s, dappled forest 0.79 → 0.31 s, plains 0.47 → 0.33 s.
- The region under the camera at the opening comes first as 4 quarters of 2 × 2 chunks ("dq" jobs, each decorates
  4 × 4 chunks instead of 6 × 6) shown until the whole region replaces them: the quarters' blocks are not exactly the
  region's (features spilling from two chunks away: a few thousand blocks in dense forests), the final ones are.
- Left in Python (by cost): speleothem_cluster / pointed_dripstone (gaussians: a shared gaussian state between C and
  Python is needed first), geode, freeze_top_layer, monster_room, underwater_magma; the mesh (~13 ms per chunk).

## p431 (04/12) — processes kept between views, jobs from the first ready worker
- Ed after p430 (23 workers, radius 8): textures 0.1 s · workers ready 3.0 s · detail under the camera 5.0 s · everything
  13.4 s (was 30.1 s); deco 35 × 0.97 s, far 24 × 1.90 s, ter 144 × 0.37 s, workers busy 60 %.
- The jobs start as soon as one worker has warmed up (before: all 23 — the slowest decided); a second warm-up of the
  same start in a worker returns at once (world3d_jobs._WARMED).
- A closing 3D view keeps its processes KEEP_S = 180 s (qtui/view3d._keep_pool / _take_pool, same jar and size, not
  broken; shut at the application's exit): the next view takes them started, and ready when it is the same place.
  Cloud, 2 workers: workers ready 4.7 → 0.5 s (another place) / 0.2 s (the same), detail under the camera 8.3 → 3.6 s.
- Ore veins: their cell-corner noises only on the 16 rows the vein band uses (49 before); chunks identical
  (26.3, 26.2, 1.21.4, 1.18.2). Terrain per chunk (cloud): ~13 ms — carvers' C 3.9, veins 3.4, biomes 1.6.

## p433 (04/12) — dripstone in C, the gaussian shared between C and Python
- The chunk random's cached gaussian (nextGaussian's second value, kept from feature to feature) now lives in an array
  both sides use (VM.gauss = deco_vm.t_gauss: [has, value]): C batches, w3_vm_place and the Python callbacks read and
  write it. IntProvider clamped_normal in C (IP_CLAMPED_NORMAL), FloatProviders (FP_*).
- In C, line for line from deco_cave: pointed dripstone / speleothem (CF_POINTED; its placement had stayed in Python
  for clamped_normal) and the dripstone / speleothem cluster (CF_CLUSTER).
- Swamp grass tint: the biome info noise for all the cells at once (same values).
- Horizon tiles: only the first 16 interleaved with the first jobs, the others after (fill the end).
- VM ≡ Python: 31 areas (26.3 incl. swamp, pale garden, peaks; 26.2; 1.19.4; 1.18.2) and with structures (a fresh
  StructWorld per mode: a mineshaft piece keeps its spider spawner between two runs of the test).
- Per region (cloud): swamp 1.04 → 0.42 s, pale garden 0.63 → 0.46 s.
- Worker memory while flying (cloud): 230 MB after warm-up, ~450 MB after 90 jobs (levels off).

## p434 (05/12) — far terrain and horizon like Distant Horizons; reopened views no longer wait
- Ed's capture (Photon): the horizon's forests were boxes on a 4-block grid (hash per cell, inset) → rows of dark
  squares. Now (world3d_mesh.lod_mesh): a smooth value noise of the world position (_vnoise, two scales) decides the
  cells under trees, at the biome's density (_cover: the noise's quantile), their height varies slowly; a canopy covers
  its whole cell (one mass with clearings), sides only toward lower neighbours; slight shade changes per cell.
- Far terrain cells of 2+ blocks (w3_lod_mesh): the column of the median height (upper), not the tallest (a cell
  touching one tree was a cube of leaves).
- Plain colours (flag 128 on those quads and the horizon's): the view side maps their layers to one-colour layers,
  each texture's average (BlockModels.avg_layer, "ssa_avg:" refs) — SSA's shaders and shader packs alike (the pack
  pipeline reads the block entity from the ref without the prefix). Cells of 1 block keep their textures.
- Before/after renders at Ed's place (seed 8451962662100848925, 1.21.4): /home/claude/opt/hz_cmp.png, far_cmp.png.
- Reopened 3D views: _take_meshes resolved every texture ref a kept worker had ever sent (hundreds, read from the jar
  one by one: 4 s of waiting, "view side 32 results in 4.8 s"); now only the layers a result uses, and the block models
  (with their textures) are shared by the views (_MODELS).

## p435 (06/12) — the cold start measured, textures read with their format named
- Measured in the cloud: a 16x16 texture is read and decoded in ~0.1 ms (3,964 of the jar in 0.1 s); preloading them or a
  disk cache would gain nothing here. Ed's first 3D view after a reboot: workers ready 7.9 s (0.4–1.6 s afterwards).
- The opening report gets a third line when new worker processes started: "3D view workers (started now): process
  created · Python · numpy · waiting for its warm-up · world data · block models · terrain · decoration · structures ·
  mesh" (median of each step over the workers; world3d_jobs.warm returns (pid, seconds, steps); the process creation
  time from GetProcessTimes / /proc). Kept processes (a closed view's) add no line.
- "3D view details" ends with "N textures read in X s" (BlockModels.n_read / t_read, this view's share).
- mc_assets.texture: QImage.fromData(data, "PNG") (same pixels for the 3,964 textures of 26.3; without the format Qt
  probes its image plugins — crash.log shows 0xc0000139, a plugin DLL failing to load, at that line at every start
  on Ed's PC). Falls back to probing if PNG fails.

## p436 (06/12) — the view side measured, merge ×2
- Ed after p435 (no reboot): workers ready 3.7 s, detail under the camera 7.0 s, view side 23 results in 3.2 s (longest
  wait 2.9 s) with 94 textures read in 0.02 s → the textures are not the view side's cost; the stall delays the detail.
- Report: "· slowest X s (kind) · time in: textures, layers, merge, shader pack start, shader pack conversion" (the view
  side's slowest result; _vparts in _take_meshes, View3DGL._t_pack_init / _t_pack_conv in add_chunk).
- _merge: one copy straight into the result (a copy per part then np.concatenate before): 15 → 6.5 ms for ~1 M
  vertices, identical arrays.
- world3d_jobs._proc_start on Windows: GetProcessTimes typed (the pseudo-handle -1 as an untyped argument overflowed:
  "process created" and "Python" were missing from Ed's line).
- Only 11 of 23 workers reported a cold start: early workers took two warm-ups (the second returns at once), the
  others started on real jobs (their first job pays the warm-up). Same total work.

## p437 (06/12) — shader pack conversion in C, floating islands in the far terrain
- Ed's report after p436: "time in: … shader pack conversion 3.10 s" — PackRenderer.convert (numpy, on the view's
  mesh thread) was the view side's stall. Now world3d_native.c w3_pack_convert (same arithmetic: uv in double, the
  AO alpha from a 4-entry table computed by numpy, numpy's int8 abs, the entity fallbacks in the same order), entity
  per layer from a lookup table filled by layer_entity; the GIL is released. Byte-identical to numpy on 3 M real
  vertices + 400 k random ones (uv far outside [0, 1], normals −128..127, half overlays); 1.30 → 0.18 s.
  SSA_PACK_PY=1 forces numpy; an older terrain lib → numpy.
- Far terrain (w3_lod_mesh / lod_column): a run of 7+ blocks was "solid ground" and drawn down to the world's bottom —
  a windswept floating island became a pillar standing in the sea (Ed, seed -7487286002246993670, 1.21.4, near
  -20459 101 -6566). Now only when it reaches below the sea (y < 63) or is the 4th run; a thick run above keeps its
  bottom, gets an underside (faces are culled) and the column goes on below it. Render before/after:
  /home/claude/opt/p435/isl_before.png, isl_after.png. The horizon (heights only) can't know: still pillars there.

## p438–p439 (06/12) — menu banner, imported packs warning, the centre region's timeline
- p438: "View in 3D" as the first entry of the map's right-click menu (qtui/menu_banner.py, a QWidgetAction banner);
  a warning on the Shaders page when "Other" is chosen, "· experimental" in the status card.
- Ed after p437: view side fixed (longest wait 0.1 s, pack conversion 0.72 s in all), but still ~3 s between "workers
  ready" (3.9 s) and "detail under the camera" (6.9 s); no "dq" in his last reports.
- p439: a 4th line "3D view centre: terrain around it · quarters: terrain / sent / started / first done / back (all
  back) · whole region: sent / started / done / back · drawn (… terrain jobs under it, plans redone while opening: N,
  workers ready)" — _ctl filled in _submit / _took / _poll (_centre_ter) / _report_times; "plans redone" counts
  _jobs_for_view(stream=True) before the centre is drawn (a moving camera drops the quarters).

## p440 (06/12) — processes started on hover, each warmed before any job, the first plan kept
- Ed's 4th line after p439: "terrain around it 5.8 s · quarters: terrain 4.7 · sent – … · plans redone while opening:
  1, workers ready 3.7 s". Two causes:
  - _stream_tick re-planned at once (the camera is put 56 blocks from the start, > 12) → the quarters were dropped.
    Now no re-plan while the camera hasn't moved 12 blocks since the opening (_cam_open; the first plan is already
    ordered from the camera, _aim_from_camera).
  - only ~11 of 23 workers took a warm-up; the others paid it inside their first terrain job (the centre's terrain
    5.8 s for 0.4 s jobs). world3d_jobs.init_worker(jar, maps, warm_args): every process warms itself for the start
    before taking any job; its steps are reported by the next warm() call (_STEPS).
- view3d.prestart(seed, mc, large, x, z, version): "View in 3D" hovered in the map's menu (menu_banner on_hover, once)
  → a pool started in a thread with a third of the workers (pings, below normal priority — Ed: not 100 % CPU for a
  maybe), warmed for that place, kept PRE_KEEP_S = 60 s (_keep_pool(keep=)); the view waits up to 3 s for a prestart
  still making its pool, then takes it. Cloud: workers ready 5.5 → 0.4 s, detail under the camera 10.0 → 5.6 s.

## p441 (06/12) — jobs start on the processes already there, the window's reading prefetched on hover
- Ed after p440 (hovered then clicked): workers ready 1.7 s, detail under the camera 2.9 s (6.7 before), everything
  8.4 s; centre: terrain 2.4, quarters back 2.9.
- _make_pool: warms submitted first only to the processes already there (kept / started on hover: no process to
  start before the first job), the missing ones started by a thread (spawn_rest); meanwhile the pool (_pool_class,
  a ProcessPoolExecutor subclass) never starts a process from the GUI thread (_adjust_process_count skipped there
  while _spawning: a job waits in the queue, no freeze).
- prestart also prepares what the window reads before planning: the camera's height (_surface_h, _H_CACHE), the
  colour maps (_maps_for, _MAPS), the block models (_MODELS).
- "3D view centre" starts with "window: jar read · loaded · first plan · all workers started".

## p442 (06/12) — the shader pack's text work kept and done on hover, the loading thread at once
- Ed after p441: detail under the camera 2.5 s, but "jar read 1.2" — the loading thread started from
  QTimer.singleShot(0) after the window's first images: OpenGL + Photon set up on show (initializeGL), and Photon's
  programs were preprocessed in Python there (cloud: preprocess 10.6 s + include expansion 2.6 s of 20 s under a
  profiler; ~1.1 s for the 31 programs without).
- shaderpack.load(path): one ShaderPack per file (mtime, size) shared by the views; expand_includes and
  program_source kept per pack (key: rel, extra, option overrides); view3d_pack._active_source kept per text;
  _prog_sources (the text part of _Prog); view3d_pack.prepare(path) runs it for the wanted programs — called by
  view3d.prestart (hover). Sources identical to before (31 programs, sources + active texts); after prepare the text
  work is 0.07 s instead of 1.13 s.
- View3DWindow starts its loading thread in __init__ (self._start()), not after the first images.
- "3D view centre" starts with "OpenGL start X s (shader pack Y s)" (View3DGL._t_init_gl / _t_init_pack).
- Left: the first plan is made on the GUI thread (_load_check), after initializeGL; cloud with Photon on llvmpipe:
  OpenGL start 2.4 s → first plan 3.3 s.

## p443 (08/12) — console: one line
- Ed after p442 (hover + click): OpenGL start 0.2 s, first plan 0.4 s, detail under the camera 1.4 s (11.3 s on 03/12),
  everything 8.3 s. Optimisation of the opening closed by Ed.
- The console keeps "3D view opened: loaded · workers ready · detail under the camera · everything" (+ the old
  libcubiomes note); "details", "workers", "centre" only with SSA_3D_DETAILS=1.

## p525 (22/12) — 26.4 exact in the 3D view (Ice Caves included)
- What 26.4 changed in the game's code (jar 26.3 ↔ 26.4, bytecode; mc ≥ 36 in the code, C and Python):
  - OreFeature: by columns (x, z, then y), another random order → ore_264 / _ore_264 (flag 0x10000 in the size);
  - SpeleothemClusterFeature: placement_options (ceiling only, no water, attached base), room left checked;
  - CrevasseFeature (ice crevasse): CF_CREVASSE / deco_cave.crevasse. CFR 0.151 gives the wrong order for the step
    and the turn: read the bytecode;
  - TreeFeature.updateLeaves: from the tree's own logs, all its leaves in the shape (vines at its edge);
  - biomes read in the chunk, block by block: y clamped to −64 … 319 (features above 319);
  - one water / lava fluid with a "source" state (matching_fluids); mushrooms survive on any solid centre;
  - ice crystals survive on a sturdy top.
- blocks3d.json.gz: the 25 blocks of 26.4 (icicle, ice_crystal, brittle_ice…). blockrot.json.gz rebuilt with 26.4:
  it stopped at 26.2 — poplar and wool / concrete stairs of the 26.3 camps were never turned nor sturdy.
- Checked against two 26.4 servers (seed 12345, decoagent log, MARGIN=5: all the chunks the server decorated):
  no structures, 16 areas of 4 × 4 chunks: 14 at 99.9 – 100 % (the 6 of ice caves 99.98 – 100 %; the 3 re-run with the
  former code gave 97.98 – 99.7 %), lush caves 99.6 %, old growth pine taiga 98.0 %;
  structures, 23 areas: 20 at 99.9 – 100 % (villages, camps, monument, mansion, stronghold, trial chambers, ancient
  city…), taiga village 99.5 % (a house one block off), ocean ruin over lush caves 98.7 %, jungle 98.5 %.
- What is left: single terrain blocks where the game (float densities) and SSA (double) fall on either side of 0.
  Followed block by block in two places (swamp −1780 −19 −1766, jungle −1557 71 21): one such block changes the random
  of all that follows (moss, sculk, trees). The other gaps look the same but were not followed. Doing the terrain in
  float (26.3+) is the way to fix it.
- C ≡ Python on 6 areas; 1.18.2, 1.19.4, 1.21.4, 26.1 – 26.3 unchanged (6 areas each). featcmp.py: loops of one
  feature merged, the placed feature's name; check_deco.py ALL=1 lists every block that differs.
