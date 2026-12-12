"""world3d_jobs.py — (21/11) the 3D view's background work, in worker processes (no Qt): a square region of
chunks generated (terrain + decoration) and handed back as padded block arrays with their own palette.

    region_job(seed, mc, large, cx0, cz0, n, decorate) →
        {"palette": [state strings], "chunks": {(cx, cz): uint16 [386, 18, 18]}, "biomes": {(cx, cz): int16 [20, 20]},
         "heights": {(cx, cz): int16 [16, 16]}}

The region's chunks are complete: their neighbours one chunk around are decorated too (features spill over
chunk borders), which needs the terrain of two chunks around.
"""
import os
import time as _time
_T_NP0 = _time.time()               # (06/12) a worker's cold start, step by step (the view's opening report)
import numpy as np                  # noqa: E402
_T_NP1 = _time.time()
_T_INIT = None

MIN_Y, HEIGHT = -64, 384
_CACHE = {}
_MESH_ARGS = None
_MESHERS = {}


def init_worker(jar_path, maps, warm_args=None):
    """ProcessPoolExecutor initializer: the user's jar (block models) and the colour maps, for meshing here.
    (06/12) warm_args (seed, mc, large, cx, cz): the process makes itself ready for that start before taking any
    job (before: the workers that started late took a real job first and paid their warm-up in it)."""
    global _MESH_ARGS, _T_INIT
    _MESH_ARGS = (jar_path, maps)
    # (26/11) below the interface: the 3D view stays smooth while every core generates
    try:
        if os.name == "nt":
            import ctypes
            k32 = ctypes.windll.kernel32
            k32.SetPriorityClass(k32.GetCurrentProcess(), 0x4000)      # BELOW_NORMAL_PRIORITY_CLASS
        else:
            os.nice(5)
    except Exception:
        pass
    _T_INIT = _time.time()
    if warm_args is not None:
        try:
            warm(*warm_args, _keep=True)
        except Exception:      # noqa: BLE001  (never in the initializer: the pool would be broken)
            pass


def _proc_start():
    """(06/12) when the OS created this process (time.time() scale), or None."""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)     # (06/12) own copy, typed (the pseudo-handle -1
            k32.GetCurrentProcess.restype = wintypes.HANDLE           # overflowed an untyped int argument)
            k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
            k32.GetProcessTimes.restype = wintypes.BOOL
            ft = [wintypes.FILETIME() for _ in range(4)]
            if not k32.GetProcessTimes(k32.GetCurrentProcess(), *[ctypes.byref(f) for f in ft]):
                return None
            t = (ft[0].dwHighDateTime << 32) | ft[0].dwLowDateTime          # 100 ns since 1601
            return t / 1e7 - 11644473600.0
        with open("/proc/self/stat") as f:
            start = int(f.read().rsplit(")", 1)[1].split()[19])
        with open("/proc/stat") as f:
            btime = next(int(ln.split()[1]) for ln in f if ln.startswith("btime"))
        return btime + start / os.sysconf("SC_CLK_TCK")
    except Exception:
        return None


def ping():
    """(27/11) nothing: starts a worker process ahead of the work."""
    return os.getpid()


def timed(fn, *args, **kw):
    """(04/12) fn(*args, **kw) with its time in this worker, for the view's opening report:
    {"_res": result, "_s": start (time.time()), "_w": seconds, "_pid": pid}."""
    import time
    t = time.time()
    res = fn(*args, **kw)
    return {"_res": res, "_s": t, "_w": time.time() - t, "_pid": os.getpid()}


def warm(seed, mc, large, cx, cz, _keep=False):
    """(03/12) a worker made ready while the view still loads its textures, instead of during its first job:
    the world's data and noises, the structures around the start (their layouts are kept), the block models,
    and the decoration of the start chunk once (its features compiled). Nothing it makes is kept but the
    caches: the start chunk is decorated without the structures (a mineshaft piece remembers its spider
    spawner). Returns (pid, seconds, steps): (06/12) steps = the cold start step by step for the view's report
    (process start, numpy, each part of the warm-up: time.time() marks), None when already warm."""
    import time
    t = time.time()
    global _STEPS
    key = (int(seed), int(mc), bool(large), int(cx), int(cz))
    if key in _WARMED:                     # (04/12) already ready for this start (a worker that took two warm-ups,
        st, _STEPS = _STEPS, None          # or the same view opened again with the processes kept); (06/12) the
        return os.getpid(), 0.0, st        # steps of a warm-up made by the initializer, reported once
    global _COLD
    st = {"warm": t}
    if _COLD:                              # the process's first warm-up: how it started (later ones: a kept process)
        st.update(proc=_proc_start(), np0=_T_NP0, np1=_T_NP1, init=_T_INIT)
        _COLD = False
    try:
        W, D = _world(seed, mc, large)
        st["world"] = time.time()
        _mesher(mc)
        st["models"] = time.time()
        lv = D.level(cx - 1, cz - 1, 3, 3)
        for x in range(cx - 1, cx + 2):
            for z in range(cz - 1, cz + 2):
                lv.add(x, z, W.chunk(x, z, freeze=False).blocks)
        st["chunks"] = time.time()
        sw, D.structures = D.structures, None
        try:
            D.decorate(lv, cx, cz)
        finally:
            D.structures = sw
        st["deco"] = time.time()
        # (04/12) the structures' layouts the first decorations will ask for (caches only: nothing placed)
        if sw is not None:
            for x in (cx - 4, cx, cx + 4):
                for z in (cz - 4, cz, cz + 4):
                    sw.tpl_starts().near(x, z)
                    sw.mineshafts_near(x, z)
            if sw.jar.json("structure", "stronghold") is not None:
                sw.strongholds().near(cx, cz)
        st["structs"] = time.time()
        # (04/12) the block models of the start chunk baked (the mesher's tables), as its first mesh would
        ms = _mesher(mc)
        if ms is not None:
            bm, me, tints = ms
            pad = np.zeros((HEIGHT + 2, 18, 18), np.uint16)
            pad[1:-1, 1:17, 1:17] = lv.chunks[(cx, cz)]
            bio = np.full((20, 20), int(next(iter(W.biome_names), 0)), np.int16)
            me.mesh(pad, tints.chunk(bio, {int(i): n for i, n in W.biome_names.items()}, cx, cz))
        st["mesh"] = time.time()
        _WARMED.add(key)
    except Exception:          # noqa: BLE001  (the jobs will say what is wrong)
        pass
    if _keep:
        _STEPS = st
    return os.getpid(), time.time() - t, st


_WARMED = set()
_COLD = True
_STEPS = None              # (06/12) the initializer's warm-up steps, until a warm() call reports them


_CUT = {}                 # (12/12) texture → has see-through texels (the view's own test: BlockModels.layer's image)


def _cut_table(bm):
    """(12/12) per texture index of this worker (bm.refs): does it have see-through texels — read from the jar the
    way the view reads its layers (16 x 16, RGBA), so that the faces are ordered as the view would."""
    refs = list(bm.refs)
    out = np.ones(len(refs), bool)
    for i, ref in enumerate(refs):
        v = _CUT.get(ref)
        if v is None:
            v = True
            try:
                img = bm.a.texture(ref)
                if img is None:
                    v = False                 # the view's magenta stand-in: opaque
                else:
                    from PySide6.QtGui import QImage
                    from PySide6.QtCore import Qt
                    if img.width() != 16:
                        img = img.scaled(16, 16, Qt.AspectRatioMode.IgnoreAspectRatio,
                                         Qt.TransformationMode.FastTransformation)
                    img = img.convertToFormat(QImage.Format.Format_RGBA8888)
                    b = np.frombuffer(img.constBits(), np.uint8, count=img.sizeInBytes()).reshape(
                        16, img.bytesPerLine() // 4, 4)
                    v = bool(b[:, :16, 3].min() < 250)
            except Exception:
                v = True
            _CUT[ref] = v
        out[i] = v
    return out


def _mesher(mc):
    """(BlockModels without images, Mesher, BiomeTints) of this worker, or None."""
    m = _MESHERS.get(mc)
    if m is None and _MESH_ARGS is not None:
        import mc_assets
        import world3d as w3
        from world3d_models import BlockModels
        from world3d_mesh import Mesher, BiomeTints
        jar, maps = _MESH_ARGS
        data = w3.data_for(mc)
        bm = BlockModels(mc_assets.Assets(jar), load_images=False)
        m = (bm, Mesher(bm, data.get("block_tags", {})), BiomeTints(maps, data["biomes"]))
        _MESHERS[mc] = m
    return m


def _world(seed, mc, large):
    k = (int(seed), int(mc), bool(large))
    try:                                  # (09/12) this process's world type = the job's (a kept process may
        import cubiomes_wrap as _cw       # have served the other one): every terrain / structure call follows it
        if _cw.get_large_biomes() != bool(large):
            _cw.set_large_biomes(bool(large))
    except Exception:
        pass
    w = _CACHE.get(k)
    if w is None:
        import world3d as w3
        import deco
        W = w3.World3D(seed, mc, large)
        D = deco.Decorator(W)
        sw = _structures(seed, mc, large)
        if sw is not None:                       # (27/11) the structures, block by block (struct3d)
            W.structures = D.structures = sw
        _CACHE.clear()
        w = _CACHE[k] = (W, D)
    return w


STRUCT_MC = tuple(range(22, 36))          # (28/11) 1.18.2 → 26.3 (loot_tables/structures3d.json.gz: each version's order); was 1.19.4+


def _structures(seed, mc, large):
    """struct3d.StructWorld with the jar's templates, or None (another version, no jar, SSA_W3_NOSTRUCT)."""
    if int(mc) not in STRUCT_MC or os.environ.get("SSA_W3_NOSTRUCT") or _MESH_ARGS is None:
        return None
    try:
        import struct3d
        sw = struct3d.StructWorld(seed, mc, _MESH_ARGS[0], large)
        if not sw.jar.structures_by_step():
            return None
        return sw
    except Exception:          # noqa: BLE001
        import traceback
        traceback.print_exc()
        return None


def deco_order(chunks, origin):
    """(27/11) the order the chunks are decorated in: outward from where the view started (the game generates
    around the player, nearest first: dense forests depend on it), then x, then z (the game's 3 × 3 start)."""
    if origin is None:
        return list(chunks)
    ox, oz = origin
    return sorted(chunks, key=lambda c: (max(abs(c[0] - ox), abs(c[1] - oz)), c[0], c[1]))


def encode_terrain(blocks):
    """(22/11) a chunk's terrain for another process: (block state names, zlib of uint8 indices) ~1-2 KB."""
    import zlib
    from blocks3d import PALETTE as P
    pres = np.nonzero(np.bincount(blocks.ravel()))[0]
    if len(pres) > 256:
        return None
    lut = np.zeros(int(pres[-1]) + 1, np.uint8)
    lut[pres] = np.arange(len(pres), dtype=np.uint8)
    return tuple(P.names[int(i)] for i in pres), zlib.compress(lut[blocks].tobytes(), 1)


def decode_terrain(enc):
    import zlib
    from blocks3d import PALETTE as P
    names, data = enc
    lut = np.array([P.id(nm) for nm in names], np.uint16)
    return lut[np.frombuffer(zlib.decompress(data), np.uint8)].reshape(HEIGHT, 16, 16)


def terrain_job(seed, mc, large, cx0, cz0, n):
    """(22/11) the bare terrain (before features) of n × n chunks, encoded for the decoration jobs."""
    W, D = _world(seed, mc, large)
    out = {}
    for cx in range(cx0, cx0 + n):
        for cz in range(cz0, cz0 + n):
            e = encode_terrain(W.chunk(cx, cz, freeze=False).blocks)
            if e is not None:
                out[(cx, cz)] = e
    return {"terrain": out}


def region_job(seed, mc, large, cx0, cz0, n, decorate=True, mesh=False, terrain=None, give=False, lod=0,
               origin=None, prep=None):
    """terrain: {(cx, cz): encode_terrain(...)} already made by other jobs (decorated regions only: the bare
    terrain before features); give: return the terrain made here (res["terrain"]) for the next jobs.
    prep (11/12): (ccx, ccz, keep) — the meshes prepared here for the 3D view (world3d_mesh.prepare_groups):
    {"groups", "deep", "tops"}, the caves' faces only for the chunks within keep chunks of (ccx, ccz) (keep < 0:
    all) — the view's process then only maps the textures (it did all this, competing with its drawing)."""
    from blocks3d import PALETTE as P
    W, D = _world(seed, mc, large)
    ring = 2 if decorate else 1
    lv = D.level(cx0 - ring, cz0 - ring, n + 2 * ring, n + 2 * ring)
    made = {}
    for cx in range(cx0 - ring, cx0 + n + ring):
        for cz in range(cz0 - ring, cz0 + n + ring):
            enc = terrain.get((cx, cz)) if (terrain and decorate) else None
            if enc is not None:
                lv.add(cx, cz, decode_terrain(enc))
                continue
            b = W.chunk(cx, cz, freeze=not decorate).blocks
            if give and decorate:
                e = encode_terrain(b)
                if e is not None:
                    made[(cx, cz)] = e
            lv.add(cx, cz, b)
    if decorate:
        todo = [(cx, cz) for cx in range(cx0 - 1, cx0 + n + 1) for cz in range(cz0 - 1, cz0 + n + 1)]
        for cx, cz in deco_order(todo, origin):
            try:
                D.decorate(lv, cx, cz)
            except Exception:          # one broken feature mustn't lose the region
                import traceback
                traceback.print_exc()
    if lod and mesh:                          # (26/11) the far terrain of the region: one mesh, cells of `lod`
        ms = _mesher(mc)
        if ms is not None:
            bm, me, tints = ms
            size = n * 16
            g = size // lod + 2
            ci = (np.arange(g) - 1) * lod + lod // 2
            X = cx0 * 16 + ci[None, :].repeat(g, 0)
            Z = cz0 * 16 + ci[:, None].repeat(g, 1)
            hy = lv.h[0][np.clip(Z - lv.bz0, 0, lv.D - 1), np.clip(X - lv.bx0, 0, lv.W - 1)]
            q = W.quart_points(X >> 2, (np.maximum(hy - 1, MIN_Y)) >> 2, Z >> 2).reshape(g, g)
            tg = np.zeros((g, g, 4, 3), np.uint8)
            for bid in np.unique(q):
                col = tints.colors(W.biome_names.get(int(bid), "minecraft:plains"))
                m = q == bid
                for k in range(4):
                    tg[m, k] = col[k]
            solid, water = me.lod_mesh_level(lv, cx0 * 16, cz0 * 16, size, lod, tg)
            return {"meshes": {"lodm": (solid, water)}, "refs": list(bm.refs), "terrain": made}
    out, bio, hts = {}, {}, {}
    used = set()
    for cx in range(cx0, cx0 + n):
        for cz in range(cz0, cz0 + n):
            pad = np.zeros((HEIGHT + 2, 18, 18), np.uint16)
            for dx in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    c = lv.chunks.get((cx + dx, cz + dz))
                    if c is None:
                        continue
                    xs = slice(15, 16) if dx < 0 else slice(0, 16) if dx == 0 else slice(0, 1)
                    zs = slice(15, 16) if dz < 0 else slice(0, 16) if dz == 0 else slice(0, 1)
                    px = slice(0, 1) if dx < 0 else slice(1, 17) if dx == 0 else slice(17, 18)
                    pz = slice(0, 1) if dz < 0 else slice(1, 17) if dz == 0 else slice(17, 18)
                    pad[1:-1, pz, px] = c[:, zs, xs]
            out[(cx, cz)] = pad
            used |= set(np.unique(pad).tolist())
            # surface heights and biomes (quart biomes at the surface, 2 blocks around)
            h = lv.hm[(cx, cz)][0]          # WORLD_SURFACE
            hts[(cx, cz)] = h.astype(np.int16)
            bx = cx * 16 + np.arange(20) - 2
            bz = cz * 16 + np.arange(20) - 2
            i, k = bx - lv.bx0, bz - lv.bz0
            hy = lv.h[0][np.clip(k, 0, lv.D - 1)][:, np.clip(i, 0, lv.W - 1)]
            qy = (np.maximum(hy - 1, MIN_Y) >> 2) + 16
            q = W.quart_box((bx[0] >> 2), (bz[0] >> 2), 6, 6)
            qx = (bx >> 2) - (bx[0] >> 2)
            qz = (bz >> 2) - (bz[0] >> 2)
            b = q[np.clip(qy, 0, 95), qz[:, None], qx[None, :]].astype(np.int16)
            bio[(cx, cz)] = b
    names = {int(i): nm for i, nm in W.biome_names.items()}
    ms = _mesher(mc) if mesh else None
    if ms is not None:
        bm, me, tints = ms
        meshes = {}
        for k, pad in out.items():
            light = _wide_light(me, lv, k[0], k[1]) if prep is not None else None
            m = me.mesh(pad, tints.chunk(bio[k], names, k[0], k[1]), light)
            meshes[k] = m if prep is not None else (m["solid"], m["water"])
        if prep is not None:
            from world3d_mesh import prepare_groups
            near = None if prep[2] < 0 else tuple(prep[:3])
            groups, deep, tops = prepare_groups(meshes, near)
            if len(prep) > 3 and prep[3]:
                # (12/12) the groups as the view draws them: faces ordered (opaque / cut-out × facing), vertices
                # compact — that work no longer in the view's process (its drawing thread shares Python with it)
                from world3d_mesh import compact, order_faces
                cut = _cut_table(bm)
                for g, (gs, gw, gc, mem) in list(groups.items()):
                    order = None
                    if len(gs):
                        lay = gs.reshape(-1, 4)["layer"][:, 0].astype(np.int64)
                        c = np.ones(len(lay), bool)
                        ok = lay < len(cut)
                        c[ok] = cut[lay[ok]]
                        gs, order = order_faces(gs, c)
                    groups[g] = (compact(gs), compact(gw), compact(gc), mem, order)

            def used(arrs):                       # the texture layers these meshes use (mapped by the view)
                u = set()
                for v in arrs:
                    if len(v):
                        u.update(np.unique(v["layer"]).tolist())
                        l2 = v["layer2"]
                        u.update(np.unique(l2[l2 != 0xFFFF]).tolist())
                return sorted(u)
            return {"groups": groups, "deep": deep, "tops": tops, "refs": list(bm.refs), "terrain": made,
                    "used": used([a for g in groups.values() for a in g[:3]])}
        return {"meshes": meshes, "refs": list(bm.refs), "terrain": made}
    used = sorted(used)
    remap = np.zeros(max(used) + 1, np.uint16)
    remap[used] = np.arange(len(used), dtype=np.uint16)
    for k in out:
        out[k] = remap[out[k]]
    return {"palette": [P.names[i] for i in used], "chunks": out, "biomes": bio, "heights": hts,
            "biome_names": {int(i): n for i, n in W.biome_names.items()}, "terrain": made}


def _wide_light(me, lv, cx, cz, M=8):
    """(11/12) a chunk's light worked out with M blocks of its neighbours around (the sky light spreads 6 blocks
    sideways), cropped to the mesher's 1-block border: the border cells had only the light straight down — wrong
    under overhangs at chunk borders (a cave mouth across a border was taken for a cave's dark inside)."""
    W = 16 + 2 * M
    wide = np.zeros((HEIGHT + 2, W, W), np.uint16)
    rng = {-1: (16 - M, 16, 0), 0: (0, 16, M), 1: (0, M, M + 16)}
    for dx in (-1, 0, 1):
        for dz in (-1, 0, 1):
            c = lv.chunks.get((cx + dx, cz + dz))
            if c is None:
                continue
            x0, x1, wx = rng[dx]
            z0, z1, wz = rng[dz]
            wide[1:-1, wz:wz + (z1 - z0), wx:wx + (x1 - x0)] = c[:, z0:z1, x0:x1]
    sky, blk = me.light(wide)
    return (np.ascontiguousarray(sky[:, M - 1:M + 17, M - 1:M + 17]),
            np.ascontiguousarray(blk[:, M - 1:M + 17, M - 1:M + 17]))


def lod_job(seed, mc, large, x0, z0, size=128, step=4, mesh=False):
    """Far terrain: the surface heights (top solid block, exact) every `step` blocks of a size×size square plus
    one cell around (int16 [n+2, n+2], n = size/step), and the noise biome at the surface of each cell."""
    import terrain
    W, D = _world(seed, mc, large)
    n = size // step
    g = terrain.surface_grid_exact(mc, seed, x0 - step, z0 - step, size + 2 * step, size + 2 * step, 1, caves=False,
                                   large=bool(large))
    h = g[step // 2::step, step // 2::step][:n + 2, :n + 2].astype(np.int16)
    ii = np.arange(n + 2)
    xs = x0 + (ii - 1) * step + step // 2
    zs = z0 + (ii - 1) * step + step // 2
    X, Z = np.meshgrid(xs, zs)                                         # [j, i]
    Y = np.maximum(h.astype(np.int64), MIN_Y)
    b = W.quart_points(X >> 2, Y >> 2, Z >> 2).reshape(n + 2, n + 2).astype(np.int16)
    res = {"x0": x0, "z0": z0, "step": step, "h": h, "b": b,
           "biome_names": {int(i): nm for i, nm in W.biome_names.items()}, "sea": W.sea}
    ms = _mesher(mc) if mesh else None
    if ms is not None:
        from world3d_mesh import lod_mesh
        bm, me, tints = ms
        m = lod_mesh(res, bm, tints.colors)
        return {"meshes": {"lod": (m["solid"], m["water"])}, "refs": list(bm.refs)}
    return res
