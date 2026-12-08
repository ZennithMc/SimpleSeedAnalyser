"""(27/11) Java (CFR-decompiled) StructurePiece methods → Python, the first pass of struct3d_scattered.py (then checked
 and cleaned by hand: entities removed, the pyramid's randoms).  python3 java2py_pieces.py SwampHutPiece.java"""
import re, sys

def conv_line(l):
    s = l.strip()
    for c in ("(BlockState)", "(Property)", "(Comparable)", "(LevelAccessor)", "(Block)", "(ResourceKey<LootTable>)",
              "(BlockGetter)", "(BlockPos)", "(Vec3i)", "(LevelReader)", "(ServerLevelAccessor)", "(long)"):
        s = s.replace(c, "")
    s = re.sub(r"\(\(Blocks\.DYED_TERRACOTTA\.(\w+)\(\)\)\.defaultBlockState\(\)\)", lambda m: f'B("minecraft:{m[1]}_terracotta")', s)
    s = re.sub(r"\(Blocks\.DYED_TERRACOTTA\.(\w+)\(\)\)\.defaultBlockState\(\)", lambda m: f'B("minecraft:{m[1]}_terracotta")', s)
    s = re.sub(r"Blocks\.(\w+)\.defaultBlockState\(\)", lambda m: f'B("minecraft:{m[1].lower()}")', s)
    s = re.sub(r"\b[A-Z]\w*Block\.([A-Z_]+)\b", lambda m: f'"{m[1].lower()}"', s)
    s = re.sub(r"Boolean\.valueOf\((true|false)\)", r'"\1"', s)
    s = re.sub(r"\b(RedstoneSide|AttachFace|StairsShape|Half|DoubleBlockHalf)\.([A-Z_]+)\b", lambda m: f'"{m[2].lower()}"', s)
    s = re.sub(r"Rotation\.(NONE|CLOCKWISE_90|CLOCKWISE_180|COUNTERCLOCKWISE_90)", lambda m: str(("NONE", "CLOCKWISE_90", "CLOCKWISE_180", "COUNTERCLOCKWISE_90").index(m[1])), s)
    s = re.sub(r"Direction\.Plane\.HORIZONTAL", "HORIZONTAL_DIRS", s)
    s = re.sub(r"Direction\.(NORTH|SOUTH|WEST|EAST|UP|DOWN)\b", lambda m: f"D_{m[1]}", s)
    s = re.sub(r"BuiltInLootTables\.\w+", "None", s)
    s = re.sub(r"(\d+\.\d+)f\b", r"F(\1)", s)
    s = re.sub(r"new BlockPos\(([^()]*)\)", r"(\1)", s)
    s = s.replace("this.", "self.").replace("chunkBB", "cb").replace("level.getRandom()", "lv.region_random")
    s = re.sub(r"\blevel\b", "lv", s)
    s = re.sub(r"\brandom\b", "rnd", s)
    s = s.replace("&&", " and ").replace("||", " or ")
    s = re.sub(r"!(?!=)", "not ", s)
    s = re.sub(r"\btrue\b", "True", s); s = re.sub(r"\bfalse\b", "False", s)
    s = re.sub(r"(\w+)\.get([XYZ])\(\)", lambda m: f"{m[1]}[{'XYZ'.index(m[2])}]", s)
    s = re.sub(r"\(\s*(not )?(\w+) \? (\w+) : (\w+)\s*\)", lambda m: f"({m[3]} if {m[1] or ''}{m[2]} else {m[4]})", s)
    s = re.sub(r"(?<=, )(not )?(\w+) \? (\w+) : (\w+)(?=,)", lambda m: f"({m[3]} if {m[1] or ''}{m[2]} else {m[4]})", s)
    # for loops
    m = re.match(r"for \((?:int )?(\w+) = ([^;]+); \1 (<=|<) ([^;]+); (?:\+\+\1|\1 \+= ([^)]+))\) \{$", s)
    if m:
        v, a, op, b, k = m[1], m[2], m[3], m[4], m[5] or "1"
        return f"for {v} in jrange({a}, {b}{' + 1' if op == '<=' else ''}, {k}):", +1
    m = re.match(r"for \((?:\w+ )?(\w+) : (.+)\) \{$", s)
    if m:
        return f"for {m[1]} in {m[2]}:", +1
    m = re.match(r"if \((.*)\) \{$", s)
    if m:
        return f"if {m[1]}:", +1
    if s == "} else {":
        return "else:", 0
    if s == "}":
        return None, -1
    m = re.match(r"if \((.*)\) (continue|return|break);$", s)
    if m:
        return f"if {m[1]}: {m[2]}", 0
    m = re.match(r"(?:final )?(?:BlockState|int|boolean|float|BlockPos(?:\.MutableBlockPos)?|RandomSource) (\w+)( = (.*))?;$", s)
    if m:
        if not m[2]:
            return "", 0
        s = f"{m[1]} = {m[3]};"
    s = s.rstrip(";")
    return s, 0

def convert(lines, indent=2):
    out, lvl = [], indent
    for l in lines:
        if not l.strip():
            continue
        r = conv_line(l)
        txt, d = r
        if d == -1:
            lvl -= 1
            continue
        if txt == "else:":
            out.append("    " * (lvl - 1) + "else:")
            continue
        if txt:
            out.append("    " * lvl + txt)
        if d == 1:
            lvl += 1
    return out

if __name__ == "__main__":
    src = open(sys.argv[1]).read().split("\n")
    # methods: from 'public void postProcess' / 'private void ...' to matching close
    i = 0
    res = []
    while i < len(src):
        l = src[i]
        m = re.match(r"\s+(?:public|private|protected) (?:static )?(\w+) (\w+)\((.*)\) \{$", l)
        if m and m[2] not in ("addAdditionalSaveData",) and not m[2][0].isupper():
            depth, body, j = 1, [], i + 1
            while depth:
                t = src[j]
                depth += t.count("{") - t.count("}")
                if depth:
                    body.append(t)
                j += 1
            args = [a.split()[-1] for a in m[3].split(", ") if a]
            args = [{"level": "lv", "chunkBB": "cb", "random": "rnd"}.get(a, a) for a in args]
            res.append(f"    def {m[2]}(self, {', '.join(args)}):")
            res += convert(body)
            res.append("")
            i = j
            continue
        i += 1
    print("\n".join(res))
