"""shaderpack.py — (27/11) Minecraft shader packs (OptiFine / Iris format) for the 3D view, without Qt.

    pack = ShaderPack("photon_v1.4.zip")            # a .zip or a folder with shaders/ inside
    src = pack.program_source("world0/gbuffers_terrain.fsh")   # #include expanded, standard macros added
    pack.properties()                               # shaders.properties, preprocessed (enabled programs, flips…)
    pack.block_ids()                                # block name (+ state) → mc_Entity id (block.properties)
    pack.custom_uniforms()                          # uniform.* / variable.* as evaluable expressions

What a pack expects from the game (passes, buffers, uniforms, vertex data) is in qtui/view3d_pack.py.
"""
import math
import os
import re
import zipfile

MC_VERSION = 12111           # the macros a pack sees: Minecraft 1.21.11, OpenGL 4.5 (the context asked for)
GL_VERSION = 450
GLSL_VERSION = 450

# OptiFine's render stages (MC_RENDER_STAGE_*)
RENDER_STAGES = ["NONE", "SKY", "SUNSET", "CUSTOM_SKY", "SUN", "MOON", "STARS", "VOID", "TERRAIN_SOLID",
                 "TERRAIN_CUTOUT_MIPPED", "TERRAIN_CUTOUT", "ENTITIES", "BLOCK_ENTITIES", "DESTROY", "OUTLINE",
                 "DEBUG", "HAND_SOLID", "TERRAIN_TRANSLUCENT", "TRIPWIRE", "PARTICLES", "CLOUDS", "RAIN_SNOW",
                 "WORLD_BORDER", "HAND_TRANSLUCENT"]


# ── reading ────────────────────────────────────────────────────────────────
_LOADED = {}


def load(path):
    """(06/12) the ShaderPack of a file, shared by the 3D views (its expanded sources are kept: a 3D view opening
    again doesn't preprocess the whole pack again); a new one when the file changed."""
    try:
        st = os.stat(path)
        key = (os.path.abspath(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return ShaderPack(path)
    p = _LOADED.get(key)
    if p is None:
        p = ShaderPack(path)
        if len(_LOADED) > 4:
            _LOADED.clear()
        _LOADED[key] = p
    return p


class ShaderPack:
    def __init__(self, path):
        self.path = path
        self._inc = {}                   # (06/12) rel → its source with the includes expanded
        self._ps = {}                    # (06/12) (rel, extra, overrides) → program_source
        self._zip = None
        self._files = {}             # name relative to shaders/ → bytes (zip) or path (folder)
        if os.path.isdir(path):
            root = path if os.path.isdir(os.path.join(path, "shaders")) else None
            if root is None:
                for d in os.listdir(path):
                    if os.path.isdir(os.path.join(path, d, "shaders")):
                        root = os.path.join(path, d)
                        break
            if root is None:
                raise ValueError("no shaders/ folder in this pack")
            base = os.path.join(root, "shaders")
            for dp, _dn, fn in os.walk(base):
                for f in fn:
                    full = os.path.join(dp, f)
                    self._files[os.path.relpath(full, base).replace(os.sep, "/")] = full
            self.root_dir = root
        else:
            self._zip = zipfile.ZipFile(path)
            names = self._zip.namelist()
            pre = None
            for n in names:
                i = n.find("shaders/")
                if i >= 0 and (i == 0 or n[i - 1] == "/"):
                    p = n[:i + len("shaders/")]
                    if pre is None or len(p) < len(pre):
                        pre = p
            if pre is None:
                raise ValueError("no shaders/ folder in this pack")
            for n in names:
                if n.startswith(pre) and not n.endswith("/"):
                    self._files[n[len(pre):]] = n
            self.root_dir = None
        self.name = os.path.splitext(os.path.basename(path.rstrip("/\\")))[0]
        self._macros = None
        self._props = None
        self.option_overrides = {}       # option name → value (True / False / text), later from a settings screen
        for kv in filter(None, os.environ.get("SSA_PACK_OPTS", "").split(",")):     # tests: NAME=1,OTHER=0
            k, _, v = kv.partition("=")
            self.option_overrides[k.strip()] = True if v in ("", "1", "true") else False if v in ("0", "false") else v

    def exists(self, rel):
        return rel.lstrip("/") in self._files

    def read_bytes(self, rel):
        f = self._files.get(rel.lstrip("/"))
        if f is None:
            return None
        if self._zip is not None:
            return self._zip.read(f)
        with open(f, "rb") as fh:
            return fh.read()

    def read(self, rel):
        b = self.read_bytes(rel)
        return None if b is None else b.decode("utf-8", "replace").replace("\r\n", "\n")

    def files(self):
        return list(self._files)

    # ── macros: the standard ones + the pack's options (their defaults in settings.glsl & co) ──
    def standard_macros(self):
        m = {"MC_VERSION": str(MC_VERSION), "MC_GL_VERSION": str(GL_VERSION), "MC_GLSL_VERSION": str(GLSL_VERSION),
             "MC_RENDER_QUALITY": "1.0", "MC_SHADOW_QUALITY": "1.0", "MC_HAND_DEPTH": "0.125",
             "MC_OLD_HAND_LIGHT": "", "MC_OLD_LIGHTING": "", "MC_GL_VENDOR_OTHER": "", "MC_GL_RENDERER_OTHER": "",
             "MC_TEXTURE_FORMAT_LAB_PBR": "", "MC_TEXTURE_FORMAT_LAB_PBR_1_3": ""}
        m["MC_OS_WINDOWS" if os.name == "nt" else "MC_OS_LINUX"] = ""
        for i, n in enumerate(RENDER_STAGES):
            m["MC_RENDER_STAGE_" + n] = str(i)
        # the pack's own options (#define NAME value // [..] and //#define NAME)
        m.update(self.option_defaults())
        consts = {k for k, o in self.options().items() if o[0] == "const"} if self.option_overrides else set()
        for k, v in self.option_overrides.items():
            if k in consts:
                continue                            # (12/12) a const option: its line rewritten, not a macro
            if v is False:
                m.pop(k, None)
            else:
                m[k] = "" if v is True else str(v)
        return m

    def option_defaults(self):
        """The options' defaults: every active #define of the settings files (their #ifs taken as written)."""
        if self._macros is not None:
            return dict(self._macros)
        out = {}
        for rel in ("settings.glsl", "lib/settings.glsl", "include/settings.glsl", "lib/common.glsl"):
            src = self.read(rel)
            if src is None:
                continue
            for line in _join_continuations(src).split("\n"):
                mm = re.match(r"\s*#define\s+([A-Za-z_]\w*)\s*(.*?)\s*(//.*)?$", line)
                if mm and "(" not in mm.group(1):
                    out[mm.group(1)] = mm.group(2)
        self._macros = out
        return dict(out)

    # ── (12/12) the pack's own settings screen (as Iris shows it): options, menus, sliders, profiles, names ──
    def iris_only(self):
        """(12/12) options that need Iris itself (the pack shows an error screen without it: "#if defined X && !defined
        IS_IRIS"), e.g. Photon's Colored Lights (Iris' custom images): kept off, shown unavailable."""
        if getattr(self, "_iris", None) is None:
            names = set(self.options())
            out = set()
            for rel in self.files():
                if rel.endswith((".fsh", ".vsh", ".csh", ".glsl", ".gsh")):
                    txt = self.read(rel) or ""
                    if "IS_IRIS" in txt:
                        out.update(re.findall(r"defined\s*\(?\s*([A-Za-z_]\w*)\s*\)?\s*&&\s*!\s*defined\s*\(?\s*IS_IRIS", txt))
            self._iris = out & names
        return self._iris

    def set_overrides(self, ov):
        """The user's option values ({name: True / False / text}); sources and properties made again with them.
        (12/12) the options that need Iris are kept off."""
        self.option_overrides = {k: v for k, v in dict(ov or {}).items() if k not in self.iris_only()}
        for k in self.iris_only():
            if self.options()[k][0] == "bool" and self.options()[k][1]:
                self.option_overrides[k] = False
        for kv in filter(None, os.environ.get("SSA_PACK_OPTS", "").split(",")):     # tests: NAME=1,OTHER=0
            k, _, v = kv.partition("=")
            self.option_overrides[k.strip()] = True if v in ("", "1", "true") else False if v in ("0", "false") else v
        self._props = None

    def options(self):
        """{name: (kind, default, values)} — kind "bool" (#define NAME / //#define NAME), "value" (#define NAME v //
        [a b c]) or "const" (const type NAME = v; // [a b c]); values: the allowed ones (None for a bool)."""
        if getattr(self, "_opts", None) is not None:
            return self._opts
        out = {}
        named = set()
        for v in self.screens().values():
            named.update(t for t in v if not t.startswith(("[", "<")) and t != "*")
        for prof in self._raw_profiles().values():
            for t in prof:
                named.add(t.lstrip("!").split("=", 1)[0])
        for rel in ("settings.glsl", "lib/settings.glsl", "include/settings.glsl", "lib/common.glsl"):
            src = self.read(rel)
            if src is None:
                continue
            for line in _join_continuations(src).split("\n"):
                m = re.match(r"\s*(//)?\s*#define\s+([A-Za-z_]\w*)\s*(//.*)?$", line)
                if m and (m.group(2) in named or m.group(1) is None) and not m.group(2).startswith("INCLUDE"):
                    if m.group(2) in named:
                        out.setdefault(m.group(2), ("bool", m.group(1) is None, None))
                    continue
                m = re.match(r"\s*#define\s+([A-Za-z_]\w*)\s+(\S+)\s*//[^\[]*\[([^\]]*)\]", line)
                if m:
                    out.setdefault(m.group(1), ("value", m.group(2), m.group(3).split()))
                    continue
                m = re.match(r"\s*const\s+\w+\s+([A-Za-z_]\w*)\s*=\s*([^;]+);\s*//[^\[]*\[([^\]]*)\]", line)
                if m:
                    out.setdefault(m.group(1), ("const", m.group(2).strip(), m.group(3).split()))
        self._opts = out
        return out

    def screens(self):
        """{"": the main screen's items, "name": a sub-screen's} — items: OPTION, [screen], <empty>, <profile>, *."""
        if getattr(self, "_screens", None) is not None:
            return self._screens
        out = {}
        for k, v in self._raw_props().items():
            if k == "screen":
                out[""] = v.split()
            elif k.startswith("screen.") and not k.endswith(".columns"):
                out[k[7:]] = v.split()
        self._screens = out
        return out

    def sliders(self):
        return set(self._raw_props().get("sliders", "").split())

    def _raw_props(self):
        """shaders.properties as written (no #if taken out: the settings screen lists every option)."""
        if getattr(self, "_rawp", None) is None:
            txt = self.read("shaders.properties") or ""
            props = {}
            for line in _join_continuations(txt).split("\n"):
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                props.setdefault(k.strip(), v.strip())
            self._rawp = props
        return self._rawp

    def _raw_profiles(self):
        return {k[8:]: v.split() for k, v in self._raw_props().items() if k.startswith("profile.")}

    def profiles(self):
        """{profile name: {option: True / False / text}} (a profile naming another takes its values first)."""
        raw = self._raw_profiles()
        out = {}

        def resolve(name, depth=0):
            vals = {}
            for t in raw.get(name, ()):
                if t.startswith("profile.") and depth < 8:
                    vals.update(resolve(t[8:], depth + 1))
                elif t.startswith("!"):
                    vals[t[1:]] = False
                elif "=" in t:
                    k, v = t.split("=", 1)
                    vals[k] = v
                else:
                    vals[t] = True
            return vals
        for n in raw:
            out[n] = resolve(n)
        return out

    def lang(self, code="en_US"):
        """The pack's names and help (lang/<code>.lang, else en_US): {"option.X": …, "option.X.comment": …,
        "value.X.v": …, "screen.X": …, "profile.X": …} — Minecraft's § colour codes taken out."""
        for c in (code, "en_US", "en_us"):
            txt = self.read(f"lang/{c}.lang")
            if txt:
                out = {}
                for line in txt.split("\n"):
                    s = line.strip()
                    if not s or s.startswith("#") or "=" not in s:
                        continue
                    k, v = s.split("=", 1)
                    out[k.strip()] = re.sub(r"§.", "", v.strip())
                return out
        return {}

    # ── GLSL ──
    def expand_includes(self, rel, depth=0):
        got = self._inc.get(rel)
        if got is not None:
            return got
        src = self.read(rel)
        if src is None:
            raise FileNotFoundError(rel)
        if depth > 40:
            raise RecursionError("#include too deep at " + rel)
        out = []
        base = rel.rsplit("/", 1)[0] if "/" in rel else ""
        for line in src.split("\n"):
            mm = re.match(r'\s*#include\s+"([^"]+)"', line)
            if mm:
                inc = mm.group(1)
                path = inc.lstrip("/") if inc.startswith("/") else (base + "/" + inc if base else inc)
                path = _normpath(path)
                out.append(self.expand_includes(path, depth + 1))
            else:
                out.append(line)
        res = "\n".join(out)
        self._inc[rel] = res
        return res

    def program_source(self, rel, extra=None):
        """The program's GLSL: includes expanded, after #version the standard macros (+ extra)."""
        key = (rel, tuple(sorted((extra or {}).items())), tuple(sorted((k, str(v)) for k, v in
                                                                      self.option_overrides.items())))
        got = self._ps.get(key)
        if got is None:
            got = self._ps[key] = self._program_source(rel, extra)
        return got

    def _program_source(self, rel, extra=None):
        src = self.expand_includes(rel)
        lines = src.split("\n")
        vi = next((i for i, l in enumerate(lines) if l.strip().startswith("#version")), None)
        defs = []
        mac = self.standard_macros()
        if extra:
            mac.update(extra)
        # options are already #defined in the pack's own files: only what is not there
        opts = self.option_defaults()
        for k, v in mac.items():
            if k in opts and k not in self.option_overrides:
                continue
            defs.append(f"#define {k} {v}".rstrip())
        for k, v in self.option_overrides.items():
            if v is False:
                defs.append(f"#undef {k}")
        if vi is None:
            lines = ["#version 330 compatibility"] + defs + lines
        else:
            lines = lines[:vi + 1] + defs + lines[vi + 1:]
        out = "\n".join(lines)
        if self.option_overrides:
            out = _apply_overrides(out, self.option_overrides)
        return out

    # ── shaders.properties ──
    def properties(self, world="world0"):
        if self._props is not None:
            return self._props
        txt = self.read("shaders.properties") or ""
        lines = preprocess(txt, dict(self.standard_macros()))
        props = {}
        for line in _join_continuations("\n".join(lines)).split("\n"):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if "=" not in s:
                continue
            k, v = s.split("=", 1)
            props[k.strip()] = v.strip()
        self._props = props
        return props

    def program_enabled(self, world, name):
        v = self.properties().get(f"program.{world}/{name}.enabled")
        if v is None:
            return True
        return eval_condition(v, self.standard_macros())

    # ── block.properties → mc_Entity ids ──
    def block_ids(self):
        """{block name: id} and {(block name, state key, value): id} for the ids with states."""
        txt = self.read("block.properties") or ""
        mac = dict(self.standard_macros())
        lines = preprocess(txt, mac)
        names, states = {}, {}
        for line in _join_continuations("\n".join(lines)).split("\n"):
            s = line.strip()
            mm = re.match(r"block\.(\d+)\s*=\s*(.*)$", s)
            if not mm:
                continue
            bid = int(mm.group(1))
            for tok in mm.group(2).split():
                tok = mac.get(tok, tok)            # a #defined list (tags_…): its items
                for t in tok.split():
                    if t.startswith("%"):
                        continue                    # Iris block tags: not resolved here
                    parts = t.split(":")
                    if parts[0] == "minecraft":
                        parts = parts[1:]
                    elif len(parts) >= 2 and "=" not in parts[1]:
                        continue                    # another mod's namespace
                    if not parts or not parts[0]:
                        continue
                    nm = parts[0]
                    st = [p for p in parts[1:] if "=" in p]
                    if st:
                        for p in st:
                            k, v = p.split("=", 1)
                            states.setdefault((nm, k, v), bid)
                        # the block in a state SSA can't tell (unlit ore, unpowered rail…): only the default-looking
                        # states name the plain block (redstone_ore:lit=true must not make every ore glow)
                        if all(p.split("=", 1)[1] in _DEFAULT_STATES for p in st):
                            names.setdefault(nm, bid)
                    else:
                        names.setdefault(nm, bid)
        return names, states

    # ── custom uniforms ──
    def custom_uniforms(self):
        """[(kind 'uniform'|'variable', type, name, compiled expression)] in file order."""
        txt = self.read("shaders.properties") or ""
        mac = dict(self.standard_macros())
        lines = preprocess(txt, mac, keep_defines=True)
        out = []
        for line in _join_continuations("\n".join(lines)).split("\n"):
            s = line.strip()
            mm = re.match(r"(uniform|variable)\.(\w+)\.(\w+)\s*=\s*(.+)$", s)
            if not mm:
                continue
            kind, typ, name, expr = mm.groups()
            try:
                out.append((kind, typ, name, Expr(_subst_macros(expr, mac))))
            except Exception as e:                  # a broken one is left out (as OptiFine logs and skips)
                print(f"[shaderpack] {kind} {name}: {e}")
        # the same name twice (an #if chose one): the last wins, as in the game
        last = {}
        for i, (_k, _t, n, _e) in enumerate(out):
            last[n] = i
        return [e for i, e in enumerate(out) if last[e[2]] == i]


def _normpath(p):
    parts = []
    for s in p.split("/"):
        if s in ("", "."):
            continue
        if s == "..":
            if parts:
                parts.pop()
        else:
            parts.append(s)
    return "/".join(parts)


_DEFAULT_STATES = {"false", "lower", "y", "inactive", "none", "0", "bottom", "uprooted", "floor", "north"}


def _join_continuations(txt):
    return re.sub(r"\\[ \t]*\n(?![ \t]*#)", " ", txt)


def _apply_overrides(src, ov):
    """Option values changed by the user: the #define lines in the source rewritten."""
    for k, v in ov.items():
        if v is True:
            src = re.sub(rf"^(\s*)//\s*#define\s+{k}\b", rf"\1#define {k}", src, flags=re.M)
        elif v is False:
            src = re.sub(rf"^(\s*)#define\s+{k}\b(?![ \t]+[^/\s])", rf"\1//#define {k}", src, flags=re.M)
        else:
            src = re.sub(rf"^(\s*)#define\s+{k}\s+\S+", rf"\1#define {k} {v}", src, flags=re.M)
            # (12/12) a const option (const int shadowMapResolution = 2048; // [...])
            src = re.sub(rf"^(\s*const\s+\w+\s+{k}\s*=\s*)[^;]+;", rf"\g<1>{v};", src, flags=re.M)
    return src


def _subst_macros(expr, mac, depth=0):
    if depth > 8:
        return expr

    def rep(m):
        w = m.group(0)
        if w in mac and mac[w] != "" and not re.fullmatch(r"[A-Za-z_]\w*\(.*", mac[w]):
            return "(" + _subst_macros(mac[w], mac, depth + 1) + ")"
        return w
    return re.sub(r"\b[A-Za-z_]\w*\b", rep, expr)


# ── a C preprocessor subset (for .properties files) ─────────────────────────
def preprocess(txt, macros, keep_defines=False):
    """#define / #undef / #if / #ifdef / #ifndef / #elif / #else / #endif; lines kept where active. macros is
    updated with the #defines met."""
    out = []
    stack = []                      # (active, taken)
    for raw in _join_continuations(txt).split("\n"):
        line = raw.strip()
        active = all(a for a, _ in stack)
        mm = re.match(r"#\s*(\w+)\s*(.*)$", line)
        d = mm.group(1) if mm else None
        if d in ("if", "ifdef", "ifndef"):
            if not active:
                stack.append((False, True))
                continue
            arg = mm.group(2)
            if d == "ifdef":
                c = arg.split()[0] in macros if arg.split() else False
            elif d == "ifndef":
                c = arg.split()[0] not in macros if arg.split() else True
            else:
                c = eval_condition(arg, macros)
            stack.append((c, c))
            continue
        if d == "elif":
            if not stack:
                continue
            a, taken = stack.pop()
            outer = all(x for x, _ in stack)
            c = (not taken) and outer and eval_condition(mm.group(2), macros)
            stack.append((c, taken or c))
            continue
        if d == "else":
            if not stack:
                continue
            a, taken = stack.pop()
            stack.append((not taken, True))
            continue
        if d == "endif":
            if stack:
                stack.pop()
            continue
        if not active:
            continue
        if d == "define":
            m2 = re.match(r"([A-Za-z_]\w*)\s*(.*)$", mm.group(2))
            if m2:
                macros[m2.group(1)] = m2.group(2).split("//")[0].strip()
            if keep_defines:
                out.append("")
            continue
        if d == "undef":
            macros.pop(mm.group(2).strip(), None)
            continue
        if d in ("pragma", "error", "warning", "line", "version", "extension"):
            continue
        out.append(raw)
    return out


def eval_condition(expr, macros):
    """A #if expression (defined X, !, &&, ||, comparisons, arithmetic) or an option name ("SHADOW", "!BLOOM")."""
    e = expr.split("//")[0].strip()
    if not e:
        return False
    if e in ("true", "false"):
        return e == "true"
    e = re.sub(r"defined\s*\(\s*(\w+)\s*\)", lambda m: "1" if m.group(1) in macros else "0", e)
    e = re.sub(r"defined\s+(\w+)", lambda m: "1" if m.group(1) in macros else "0", e)

    def rep(m):
        w = m.group(0)
        if w in ("true",):
            return "1"
        if w in ("false",):
            return "0"
        if w in macros:
            v = macros[w].strip()
            if v == "":
                return "1"
            return "(" + _subst_macros(v, macros) + ")"
        return "0"
    e = re.sub(r"\b[A-Za-z_]\w*\b", rep, e)
    e = e.replace("&&", " and ").replace("||", " or ")
    e = re.sub(r"!(?!=)", " not ", e)
    e = re.sub(r"(\d+\.?\d*)[fF]\b", r"\1", e)
    try:
        return bool(eval(e, {"__builtins__": {}}, {}))
    except Exception:
        return False


# ── OptiFine's custom uniform expressions ──────────────────────────────────
_TOK = re.compile(r"\s*(?:(\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?|([A-Za-z_][\w]*(?:\.\w+)*)|(&&|\|\||==|!=|<=|>=|[-+*/%(),<>!?:]))")


class Expr:
    """A custom uniform expression, compiled to a Python closure: ev(env, state, dt) → float / bool / tuple."""

    def __init__(self, text):
        self.text = text
        self.toks = []
        pos = 0
        text = text.strip()
        while pos < len(text):
            m = _TOK.match(text, pos)
            if not m or m.end() == pos:
                raise SyntaxError(f"at {text[pos:pos + 12]!r}")
            pos = m.end()
            num, name, op = m.group(1), m.group(2), m.group(3)
            if num is not None:
                self.toks.append(("n", float(m.group(0).strip())))
            elif name is not None:
                self.toks.append(("id", name))
            elif op is not None:
                self.toks.append(("op", op))
        self.i = 0
        self.nsmooth = 0
        self.fn = self._ternary()
        if self.i != len(self.toks):
            raise SyntaxError("trailing " + str(self.toks[self.i:self.i + 3]))
        del self.toks

    def __call__(self, env, state, dt):
        return self.fn(env, state, dt)

    # parsing
    def _peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def _eat(self, op):
        t = self._peek()
        if t == ("op", op):
            self.i += 1
            return True
        return False

    def _ternary(self):
        c = self._or()
        if self._eat("?"):
            a = self._ternary()
            if not self._eat(":"):
                raise SyntaxError("? without :")
            b = self._ternary()
            return lambda e, s, d: a(e, s, d) if _truth(c(e, s, d)) else b(e, s, d)
        return c

    def _bin(self, sub, ops):
        a = sub()
        while True:
            t = self._peek()
            if t[0] == "op" and t[1] in ops:
                self.i += 1
                b = sub()
                a = _binop(t[1], a, b)
            else:
                return a

    def _or(self):
        return self._bin(self._and, ("||",))

    def _and(self):
        return self._bin(self._cmp, ("&&",))

    def _cmp(self):
        return self._bin(self._add, ("==", "!=", "<", ">", "<=", ">="))

    def _add(self):
        return self._bin(self._mul, ("+", "-"))

    def _mul(self):
        return self._bin(self._unary, ("*", "/", "%"))

    def _unary(self):
        if self._eat("-"):
            a = self._unary()
            return lambda e, s, d: _neg(a(e, s, d))
        if self._eat("+"):
            return self._unary()
        if self._eat("!"):
            a = self._unary()
            return lambda e, s, d: not _truth(a(e, s, d))
        return self._primary()

    def _primary(self):
        t = self._peek()
        if t[0] == "n":
            self.i += 1
            v = t[1]
            return lambda e, s, d: v
        if t == ("op", "("):
            self.i += 1
            a = self._ternary()
            if not self._eat(")"):
                raise SyntaxError("missing )")
            return a
        if t[0] == "id":
            self.i += 1
            name = t[1]
            if self._eat("("):
                args = []
                if not self._eat(")"):
                    while True:
                        args.append(self._ternary())
                        if self._eat(")"):
                            break
                        if not self._eat(","):
                            raise SyntaxError("missing , in " + name)
                return self._call(name, args)
            return _lookup(name)
        raise SyntaxError(f"unexpected {t}")

    def _call(self, name, args):
        f = _FUNCS.get(name)
        if name == "smooth":
            k = self.nsmooth
            self.nsmooth += 1
            # smooth([id,] value, [up, [down]])
            if len(args) == 4:
                args = args[1:]
            val = args[0]
            up = args[1] if len(args) > 1 else (lambda e, s, d: 1.0)
            dn = args[2] if len(args) > 2 else up

            def sm(e, s, d, k=k):
                v = _num(val(e, s, d))
                key = (id(self), k)
                prev = s.get(key)
                if prev is None:
                    s[key] = v
                    return v
                fade = _num(up(e, s, d)) if v > prev else _num(dn(e, s, d))
                if fade <= 0:
                    s[key] = v
                    return v
                a = 1.0 - math.exp(-d * math.log(2.0) / max(fade, 1e-6) * 2.0)
                nv = prev + (v - prev) * a
                s[key] = nv
                return nv
            return sm
        if name == "if":
            def iff(e, s, d):
                n = len(args)
                for j in range(0, n - 1, 2):
                    if _truth(args[j](e, s, d)):
                        return args[j + 1](e, s, d)
                return args[-1](e, s, d) if n % 2 else 0.0
            return iff
        if f is None:
            if name in ("vec2", "vec3", "vec4"):
                return lambda e, s, d: tuple(_num(a(e, s, d)) for a in args)
            raise SyntaxError("unknown function " + name)
        return lambda e, s, d: f(*[a(e, s, d) for a in args])


def _truth(v):
    if isinstance(v, tuple):
        return any(v)
    return bool(v)


def _num(v):
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, tuple):
        return float(v[0]) if v else 0.0
    return float(v)


def _neg(v):
    if isinstance(v, tuple):
        return tuple(-x for x in v)
    return -_num(v)


def _vec_op(op, a, b):
    if isinstance(a, tuple) or isinstance(b, tuple):
        n = len(a) if isinstance(a, tuple) else len(b)
        aa = a if isinstance(a, tuple) else (a,) * n
        bb = b if isinstance(b, tuple) else (b,) * n
        return tuple(op(_num(x), _num(y)) for x, y in zip(aa, bb))
    return op(_num(a), _num(b))


def _div(x, y):
    return x / y if y != 0 else 0.0


def _mod(x, y):
    return math.fmod(x, y) if y != 0 else 0.0


def _binop(op, a, b):
    if op == "&&":
        return lambda e, s, d: _truth(a(e, s, d)) and _truth(b(e, s, d))
    if op == "||":
        return lambda e, s, d: _truth(a(e, s, d)) or _truth(b(e, s, d))
    fs = {"+": lambda x, y: x + y, "-": lambda x, y: x - y, "*": lambda x, y: x * y, "/": _div, "%": _mod}
    if op in fs:
        g = fs[op]
        return lambda e, s, d: _vec_op(g, a(e, s, d), b(e, s, d))
    cs = {"==": lambda x, y: x == y, "!=": lambda x, y: x != y, "<": lambda x, y: x < y, ">": lambda x, y: x > y,
          "<=": lambda x, y: x <= y, ">=": lambda x, y: x >= y}
    g = cs[op]
    return lambda e, s, d: g(_num(a(e, s, d)), _num(b(e, s, d)))


_SWZ = {"x": 0, "y": 1, "z": 2, "w": 3, "r": 0, "g": 1, "b": 2, "a": 3}


def _lookup(name):
    parts = name.split(".")
    base, rest = parts[0], parts[1:]
    if base in ("true", "false") and not rest:
        v = base == "true"
        return lambda e, s, d: v
    if base == "pi" and not rest:
        return lambda e, s, d: math.pi

    def get(e, s, d):
        v = e.get(base, 0.0)
        r = rest
        if r and isinstance(v, (list, tuple)) and v and isinstance(v[0], (list, tuple)):  # a matrix: .col.row
            try:
                v = v[int(r[0])][int(r[1])]
                r = r[2:]
            except (ValueError, IndexError):
                return 0.0
        for c in r:
            if isinstance(v, tuple):
                if len(c) == 1 and c in _SWZ:
                    v = v[_SWZ[c]] if _SWZ[c] < len(v) else 0.0
                else:
                    v = tuple(v[_SWZ[ch]] for ch in c if ch in _SWZ)
            else:
                return 0.0
        return v
    return get


def _pow(x, y):
    try:
        r = math.pow(_num(x), _num(y))
        return r if isinstance(r, float) else 0.0
    except (ValueError, OverflowError):
        return 0.0


def _clamp(x, a, b):
    return min(max(_num(x), _num(a)), _num(b))


def _equals(a, b, eps=0.0):
    return abs(_num(a) - _num(b)) <= _num(eps)


_FUNCS = {
    "sin": lambda x: math.sin(_num(x)), "cos": lambda x: math.cos(_num(x)), "tan": lambda x: math.tan(_num(x)),
    "asin": lambda x: math.asin(max(-1.0, min(1.0, _num(x)))), "acos": lambda x: math.acos(max(-1.0, min(1.0, _num(x)))),
    "atan": lambda x: math.atan(_num(x)), "atan2": lambda y, x: math.atan2(_num(y), _num(x)),
    "torad": lambda x: math.radians(_num(x)), "todeg": lambda x: math.degrees(_num(x)),
    "min": lambda *a: min(_num(x) for x in a), "max": lambda *a: max(_num(x) for x in a),
    "clamp": _clamp, "abs": lambda x: abs(_num(x)), "floor": lambda x: float(math.floor(_num(x))),
    "ceil": lambda x: float(math.ceil(_num(x))), "exp": lambda x: math.exp(min(_num(x), 700.0)),
    "frac": lambda x: _num(x) - math.floor(_num(x)), "log": lambda x: math.log(max(_num(x), 1e-30)),
    "pow": lambda x, y: _pow(x, y),
    "round": lambda x: float(round(_num(x))), "signum": lambda x: float((_num(x) > 0) - (_num(x) < 0)),
    "sqrt": lambda x: math.sqrt(max(_num(x), 0.0)), "fmod": lambda x, y: _mod(_num(x), _num(y)),
    "random": lambda: __import__("random").random(), "between": lambda x, a, b: _num(a) <= _num(x) <= _num(b),
    "equals": _equals, "in": lambda x, *v: any(_num(x) == _num(y) for y in v),
    "hypot": lambda x, y: math.hypot(_num(x), _num(y)), "length": lambda v: math.sqrt(sum(_num(c) ** 2 for c in v)),
}


def evaluate_uniforms(compiled, env, state, dt):
    """Runs the custom uniforms in order: the variables go into env (for the next ones); → {uniform: value}."""
    out = {}
    for kind, typ, name, ex in compiled:
        try:
            v = ex(env, state, dt)
        except Exception:
            v = 0.0
        if typ in ("float",):
            v = _num(v)
        elif typ == "int":
            v = int(_num(v))
        elif typ == "bool":
            v = _truth(v)
        elif typ.startswith("vec"):
            n = int(typ[3])
            v = tuple(v) if isinstance(v, tuple) else (_num(v),) * n
            v = (tuple(v) + (0.0,) * n)[:n]
        env[name] = v
        if kind == "uniform":
            out[name] = (typ, v)
    return out


# ── the program's directives ───────────────────────────────────────────────
def draw_buffers(src):
    """RENDERTARGETS: 0,1 / DRAWBUFFERS:01 in the fragment source → [buffer indices] or None."""
    m = None
    for m in re.finditer(r"/\*\s*RENDERTARGETS\s*:\s*([\d,\s]+?)\s*\*/", src):
        pass
    if m:
        return [int(x) for x in re.split(r"[,\s]+", m.group(1)) if x]
    m = None
    for m in re.finditer(r"/\*\s*DRAWBUFFERS\s*:\s*([0-9A-F]+)\s*\*/", src):
        pass
    if m:
        return [int(c, 16) for c in m.group(1)]
    return None


def consts(src):
    """const int / float / bool / vec4 NAME = value; at the top level (formats, clears, shadow settings…)."""
    out = {}
    for m in re.finditer(r"const\s+(int|float|bool|vec4|ivec3)\s+(\w+)\s*=\s*([^;]+);", src):
        out[m.group(2)] = (m.group(1), m.group(3).strip())
    return out


def compute_groups(src):
    """layout (local_size_x = …) / const ivec3 workGroups = ivec3(…) / const vec2 workGroupsRender = vec2(…)."""
    loc = [1, 1, 1]
    m = re.search(r"layout\s*\(([^)]*local_size[^)]*)\)\s*in\s*;", src)
    if m:
        for k, v in re.findall(r"local_size_([xyz])\s*=\s*(\d+)", m.group(1)):
            loc["xyz".index(k)] = int(v)
    groups = render = None
    m = re.search(r"const\s+ivec3\s+workGroups\s*=\s*ivec3\s*\(([^)]*)\)", src)
    if m:
        groups = [int(eval(x, {"__builtins__": {}}, {})) for x in m.group(1).split(",")]
    m = re.search(r"const\s+vec2\s+workGroupsRender\s*=\s*vec2\s*\(([^)]*)\)", src)
    if m:
        render = [float(x) for x in m.group(1).split(",")]
    return loc, groups, render
