"""qtui/view3d_shaders.py — (21/11) GLSL 3.30 shaders of the 3D view: terrain (sun + shadow map, sky ambient,
AO, sky / block light, wind), water (refraction, absorption, fresnel, sky reflection, sun glints), the sky
(single-scattering atmosphere, sun, moon, stars, volumetric clouds), shadows and the final tone mapping."""

COMMON = r"""
#version 330 core
const float PI = 3.14159265;
uniform vec3 u_sun;          // direction toward the sun (normalised)
uniform float u_time;
uniform float u_day;         // 1 day, 0 night
// ── atmosphere (single scattering, Rayleigh + Mie) ──
const vec3 BR = vec3(5.5e-6, 13.0e-6, 22.4e-6);
const float BM = 3.5e-6;
const vec3 BO = vec3(0.65e-6, 1.881e-6, 0.085e-6);   // ozone (absorbs: deeper blue, richer sunsets)
const float RE = 6371e3, RA = 6471e3, HR = 8e3, HM = 1.2e3;
vec2 rsi(vec3 o, vec3 d, float r) {
    float b = dot(o, d), c = dot(o, o) - r * r, h = b * b - c;
    if (h < 0.0) return vec2(1e9, -1e9);
    h = sqrt(h); return vec2(-b - h, -b + h);
}
vec3 atmosphere(vec3 dir, vec3 sun, float sunI) {
    vec3 o = vec3(0.0, RE + 200.0, 0.0);
    dir.y = max(dir.y, -0.02);
    dir = normalize(dir);
    vec2 p = rsi(o, dir, RA);
    p.y = min(p.y, rsi(o, dir, RE).x > 0.0 ? rsi(o, dir, RE).x : p.y);
    p.y = min(p.y, 2.2e5);
    float ds = (p.y - max(p.x, 0.0)) / 12.0;
    float t = max(p.x, 0.0) + ds * 0.5;
    vec3 tr = vec3(0.0), tm = vec3(0.0);
    float odR = 0.0, odM = 0.0;
    float mu = dot(dir, sun);
    float pR = 3.0 / (16.0 * PI) * (1.0 + mu * mu);
    float g = 0.76;
    float pM = 3.0 / (8.0 * PI) * ((1.0 - g * g) * (1.0 + mu * mu)) / ((2.0 + g * g) * pow(1.0 + g * g - 2.0 * g * mu, 1.5));
    for (int i = 0; i < 12; i++) {
        vec3 x = o + dir * t;
        float h = length(x) - RE;
        float dR = exp(-h / HR) * ds, dM = exp(-h / HM) * ds;
        odR += dR; odM += dM;
        float ls = rsi(x, sun, RA).y / 4.0;
        float lt = ls * 0.5, lR = 0.0, lM = 0.0;
        for (int j = 0; j < 4; j++) {
            float lh = length(x + sun * lt) - RE;
            lR += exp(-lh / HR) * ls; lM += exp(-lh / HM) * ls;
            lt += ls;
        }
        vec3 att = exp(-(BR * (odR + lR) + BM * 1.1 * (odM + lM) + BO * (odR + lR)));
        tr += dR * att; tm += dM * att;
        t += ds;
    }
    return sunI * (pR * BR * tr + pM * BM * tm);
}
float hash12(vec2 p) { vec3 p3 = fract(vec3(p.xyx) * .1031); p3 += dot(p3, p3.yzx + 33.33); return fract((p3.x + p3.y) * p3.z); }
float hash13(vec3 p3) { p3 = fract(p3 * .1031); p3 += dot(p3, p3.zyx + 31.32); return fract((p3.x + p3.y) * p3.z); }
float vnoise(vec3 p) {
    vec3 i = floor(p), f = fract(p); f = f * f * (3.0 - 2.0 * f);
    return mix(mix(mix(hash13(i), hash13(i + vec3(1, 0, 0)), f.x), mix(hash13(i + vec3(0, 1, 0)), hash13(i + vec3(1, 1, 0)), f.x), f.y),
               mix(mix(hash13(i + vec3(0, 0, 1)), hash13(i + vec3(1, 0, 1)), f.x), mix(hash13(i + vec3(0, 1, 1)), hash13(i + vec3(1, 1, 1)), f.x), f.y), f.z);
}
float fbm(vec3 p) { float a = 0.5, s = 0.0; for (int i = 0; i < 5; i++) { s += a * vnoise(p); p = p * 2.03 + vec3(1.7, 9.2, 3.1); a *= 0.5; } return s; }
uniform sampler2D u_skylut;
vec3 skyLut(vec3 d) {
    d = normalize(d);
    float el = asin(clamp(d.y, -1.0, 1.0));
    float v = 0.5 + 0.5 * sign(el) * sqrt(abs(el) / (PI * 0.5));
    float u = atan(d.z, d.x) / (2.0 * PI) + 0.5;
    return texture(u_skylut, vec2(u, v)).rgb;
}
// sky radiance seen in a direction (sun + moon lit atmosphere) — computed into the LUT
vec3 skyColorFull(vec3 d) {
    vec3 c = atmosphere(d, u_sun, 22.0);
    vec3 moon = -u_sun;
    c += atmosphere(d, moon, 0.35) * vec3(0.55, 0.65, 1.0);
    c += vec3(0.0004, 0.0006, 0.0012);
    return c;
}
vec3 skyColor(vec3 d) { return skyLut(d); }
// (11/12) the fog's colour per direction, worked out once per frame into a panorama like the sky's (FOGLUT_FS):
// one read per pixel instead of three
uniform sampler2D u_foglut;
vec3 fogColorL(vec3 d) {
    d = normalize(d);
    float el = asin(clamp(d.y, -1.0, 1.0));
    float v = 0.5 + 0.5 * sign(el) * sqrt(abs(el) / (PI * 0.5));
    float u = atan(d.z, d.x) / (2.0 * PI) + 0.5;
    return texture(u_foglut, vec2(u, v)).rgb;
}
// (26/11) exponential height fog (denser in the valleys), its colour the sky toward the horizon + the sun's glow
uniform float u_fog_density;    // at u_fog_base
uniform float u_fog_base;
uniform float u_fog_falloff;
float fogAmount(vec3 rel, float camY) {
    float d = length(rel);
    float H = u_fog_falloff;
    float k = u_fog_density * exp(clamp(-(camY - u_fog_base) / H, -30.0, 10.0));
    float a = rel.y / H;
    float f = abs(a) > 1e-3 ? (1.0 - exp(clamp(-a, -30.0, 30.0))) / a : 1.0;
    return 1.0 - exp(-k * d * max(f, 0.0));
}
vec3 fogColor(vec3 vd, vec3 sunCol) {
    vec3 h = skyLut(vec3(vd.x, max(vd.y, 0.03), vd.z));
    h = mix(h, skyLut(vec3(-vd.x, max(vd.y, 0.03), -vd.z)), 0.4);     // less of the sun's glare in the haze
    vec3 z = skyLut(vec3(vd.x, 0.35, vd.z));
    float g = pow(max(dot(vd, u_sun), 0.0), 8.0);
    return mix(h, z, 0.35) * 0.9 + sunCol * g * 0.02;
}
"""

TERRAIN_VS = COMMON + r"""
// (12/12) compact vertices (24 bytes): position ×32 in shorts, its 4th short the light (sky × 256 + block)
layout(location = 0) in vec4 a_pos;
layout(location = 1) in vec2 a_uv;
layout(location = 2) in vec2 a_layers;
layout(location = 3) in vec4 a_tint;
layout(location = 4) in vec4 a_nrm;
uniform mat4 u_vp;
uniform mat4 u_shadow_vp[3];
uniform int u_ncasc;       // (11/12) 0: no shadows — their coordinates are not worked out
uniform vec3 u_offset;     // chunk origin − camera
uniform vec3 u_cam;        // camera world position (for wind phase)
uniform float u_wind;
out vec2 v_uv;
flat out vec2 v_layers;
out vec3 v_tint;
flat out int v_flags;
out vec3 v_nrm;
out float v_ao;
out vec2 v_light;
out vec3 v_rel;
out vec4 v_sh0;
out vec4 v_sh1;
out vec4 v_sh2;
void main() {
    vec3 ap = a_pos.xyz / 32.0;
    float lw = a_pos.w < 0.0 ? a_pos.w + 65536.0 : a_pos.w;
    float lsky = floor(lw / 256.0);
    vec3 p = ap + u_offset;
    int fl = int(a_tint.a * 255.0 + 0.5);
    vec3 w = p + u_cam;
    if ((fl & 4) != 0) {           // leaves
        p += u_wind * 0.035 * vec3(sin(u_time * 1.7 + w.x * 0.7 + w.y * 0.3), sin(u_time * 2.1 + w.z * 0.6) * 0.5, sin(u_time * 1.3 + w.z * 0.8 + w.y * 0.2));
    } else if ((fl & 8) != 0 && fract(ap.y) > 0.001 && a_uv.y < 0.3) {   // plant tops
        p.xz += u_wind * 0.09 * vec2(sin(u_time * 1.9 + w.x * 0.45 + w.z * 0.2), sin(u_time * 1.6 + w.z * 0.5 + w.x * 0.15));
    }
    v_uv = a_uv; v_layers = a_layers; v_tint = a_tint.rgb; v_flags = fl;
    v_nrm = a_nrm.xyz; v_ao = a_nrm.w * 127.0 / 3.0; v_light = vec2(lsky, lw - lsky * 256.0) / 255.0;
    v_rel = p;
    v_sh0 = v_sh1 = v_sh2 = vec4(0.0, 0.0, 0.0, 1.0);
    if (u_ncasc > 0) {
        v_sh0 = u_shadow_vp[0] * vec4(p, 1.0);
        if (u_ncasc > 1) v_sh1 = u_shadow_vp[1] * vec4(p, 1.0);
        if (u_ncasc > 2) v_sh2 = u_shadow_vp[2] * vec4(p, 1.0);
    }
    gl_Position = u_vp * vec4(p, 1.0);
}
"""

TERRAIN_FS = COMMON + r"""
uniform sampler2D u_mask;
uniform vec2 u_mask_org;
uniform float u_lod;
uniform vec3 u_cam;
bool hiddenLod(vec3 rel) {
    if (u_lod < 0.5) return false;
    vec2 c = floor((rel.xz + u_cam.xz) / 16.0) - u_mask_org;
    if (c.x < 0.0 || c.y < 0.0 || c.x > 255.0 || c.y > 255.0) return false;
    float m = texelFetch(u_mask, ivec2(c), 0).r;
    return u_lod < 1.5 ? m > 0.9 : m > 0.4;     // far terrain under detailed chunks, coarse tiles under both
}
uniform sampler2DArray u_tex;
uniform vec3 u_sun_col;
uniform vec3 u_amb_sky;
uniform vec3 u_amb_ground;
uniform float u_far;
in vec2 v_uv;
flat in vec2 v_layers;
in vec3 v_tint;
flat in int v_flags;
in vec3 v_nrm;
in float v_ao;
in vec2 v_light;
in vec3 v_rel;
out vec4 o_col;
uniform sampler2DShadow u_shadow0;
uniform sampler2DShadow u_shadow1;
uniform sampler2DShadow u_shadow2;
uniform int u_ncasc;
uniform vec3 u_sbias;          // depth bias per cascade
uniform vec3 u_stexel;         // texel (uv) per cascade
in vec4 v_sh0;
in vec4 v_sh1;
in vec4 v_sh2;
float pcf(sampler2DShadow sm, vec3 s, float tx, float bias) {
    float r = 0.0;
    for (int i = -1; i <= 1; i++) for (int j = -1; j <= 1; j++)
        r += texture(sm, vec3(s.xy + vec2(i, j) * tx * 0.9, s.z - bias));
    return r / 9.0;
}
bool inside(vec3 s, float m) { return s.x > m && s.x < 1.0 - m && s.y > m && s.y < 1.0 - m && s.z < 1.0; }
// the sun's visibility from the finest cascade holding the point (-1: none)
float shadowAt(float slope) {
    float k = 1.0 + 2.5 * slope;
    vec3 s0 = v_sh0.xyz / v_sh0.w * 0.5 + 0.5;
    if (u_ncasc > 0 && inside(s0, 0.02)) {
        float a = pcf(u_shadow0, s0, u_stexel.x, u_sbias.x * k);
        // fade into the next cascade near the border
        float e = min(min(s0.x, 1.0 - s0.x), min(s0.y, 1.0 - s0.y));
        vec3 s1 = v_sh1.xyz / v_sh1.w * 0.5 + 0.5;
        if (e < 0.08 && u_ncasc > 1 && inside(s1, 0.01)) a = mix(pcf(u_shadow1, s1, u_stexel.y, u_sbias.y * k), a, e / 0.08);
        return a;
    }
    vec3 s1 = v_sh1.xyz / v_sh1.w * 0.5 + 0.5;
    if (u_ncasc > 1 && inside(s1, 0.02)) return pcf(u_shadow1, s1, u_stexel.y, u_sbias.y * k);
    vec3 s2 = v_sh2.xyz / v_sh2.w * 0.5 + 0.5;
    if (u_ncasc > 2 && inside(s2, 0.01)) {
        float a = pcf(u_shadow2, s2, u_stexel.z, u_sbias.z * k);
        float e = min(min(s2.x, 1.0 - s2.x), min(s2.y, 1.0 - s2.y));
        return mix(-1.0, a, smoothstep(0.01, 0.06, e));
    }
    return -1.0;
}

void main() {
#ifndef OPAQUE
    if (hiddenLod(v_rel)) discard;
#endif
    vec4 b = texture(u_tex, vec3(v_uv, v_layers.x));
    // (27/11) far away, cut-out textures (leaves) close up with their average colour: holes the size of a pixel
    // were the grain of distant forests
    float solidk = u_lod > 0.5 ? 1.0 : smoothstep(56.0, 104.0, length(v_rel));
    if (solidk > 0.0 && b.a < 0.99) {
        vec3 avg = textureLod(u_tex, vec3(v_uv, v_layers.x), 4.0).rgb;
        b.rgb = mix(avg, b.rgb, b.a);
        b.a = mix(b.a, 1.0, solidk);
    }
    vec3 col;
    if ((v_flags & 1) != 0) {
        vec4 ov = texture(u_tex, vec3(v_uv, v_layers.y));
        col = mix(b.rgb, ov.rgb * v_tint, ov.a);
    } else {
        col = b.rgb * v_tint;
        if (v_layers.y < 65000.0) { vec4 ov = texture(u_tex, vec3(v_uv, v_layers.y)); col = mix(col, ov.rgb, ov.a); }
    }
#ifndef OPAQUE
    if (b.a < 0.5) discard;
#endif
    vec3 alb = pow(col, vec3(2.2));
    vec3 n = normalize(v_nrm);
    bool foliage = (v_flags & 12) != 0;
    float ndl = dot(n, u_sun);
    float sky = v_light.x;
    float cl = clamp(ndl, 0.0, 1.0);
#ifdef FAST
    float sh = smoothstep(0.55, 0.95, sky);
#else
    float sh = shadowAt(sqrt(1.0 - cl * cl));
    if (sh < 0.0) sh = smoothstep(0.55, 0.95, sky);
#endif
    float dif = foliage ? (0.45 + 0.55 * abs(ndl)) : max(ndl, 0.0);
    if (foliage && ndl < 0.0) sh = max(sh, 0.35 * sky);           // light through leaves
    float ao = mix(0.42, 1.0, clamp(v_ao, 0.0, 1.0));
    float face = (abs(n.y) > 0.5) ? (n.y > 0.0 ? 1.0 : 0.55) : (abs(n.x) > 0.5 ? 0.78 : 0.88);   // the game's face shading
    vec3 amb = mix(u_amb_ground, u_amb_sky, n.y * 0.5 + 0.5) * pow(sky, 1.6);
    vec3 blk = vec3(1.0, 0.62, 0.32) * pow(v_light.y, 2.4) * 1.8;
#ifdef FAST
    // (12/12) the game's light (Fast): the day's light on every face, whatever the sun's direction, with a fixed
    // shade per face (top 1, north / south 0.8, east / west 0.6, bottom 0.5); the sun adds a little warmth where it
    // shines. Faces turned from the sun were nearly black (only the sky's ambient light reached them)
    float faceS = (abs(n.y) > 0.5) ? (n.y > 0.0 ? 1.0 : 0.5) : (abs(n.z) > 0.5 ? 0.8 : 0.6);
    vec3 dayc = u_sun_col * 0.42 + u_amb_sky * 1.6 + vec3(0.02);
    vec3 lit = dayc * pow(sky, 1.4) * faceS * mix(0.7, 1.0, ao) + u_sun_col * dif * sh * 0.22 + blk * ao
               + vec3(0.012) * ao;
#else
    vec3 lit = u_sun_col * dif * sh + amb * ao * face + blk * ao + vec3(0.012) * ao;
#endif
    vec3 c = alb * lit;
    if ((v_flags & 16) != 0) c = alb * (1.6 + 1.2 * float((v_flags & 32) != 0));
    // aerial perspective: height fog, then the far edge melts into the sky
    float d = length(v_rel);
    vec3 vd = v_rel / max(d, 1e-3);
    c = mix(c, fogColorL(vd), fogAmount(v_rel, u_cam.y));
    float edge = smoothstep(u_far * 0.82, u_far, length(v_rel.xz));
    if (edge > 0.0) c = mix(c, skyColor(vec3(vd.x, max(vd.y, 0.0), vd.z)), edge);
#ifdef FAST
    o_col = vec4(finish(c), 1.0);
#else
    o_col = vec4(c, 1.0);
#endif
}
"""

SHADOW_VS = r"""
#version 330 core
layout(location = 0) in vec4 a_pos;
layout(location = 1) in vec2 a_uv;
layout(location = 2) in vec2 a_layers;
layout(location = 3) in vec4 a_tint;
uniform mat4 u_vp;
uniform vec3 u_offset;
out vec2 v_uv;
out vec3 v_rel;
flat out float v_layer;
void main() {
    v_uv = a_uv; v_layer = a_layers.x;
    v_rel = a_pos.xyz / 32.0 + u_offset;
    gl_Position = u_vp * vec4(v_rel, 1.0);
}
"""

SHADOW_FS = r"""
#version 330 core
uniform sampler2DArray u_tex;
uniform sampler2D u_mask;
uniform vec2 u_mask_org;
uniform float u_lod;
uniform vec3 u_cam;
in vec2 v_uv;
in vec3 v_rel;
flat in float v_layer;
void main() {
    if (u_lod > 0.5) {
        vec2 c = floor((v_rel.xz + u_cam.xz) / 16.0) - u_mask_org;
        if (c.x >= 0.0 && c.y >= 0.0 && c.x <= 255.0 && c.y <= 255.0 && texelFetch(u_mask, ivec2(c), 0).r > 0.9) discard;
    }
    if (texture(u_tex, vec3(v_uv, v_layer)).a < 0.5) discard;
}
"""

WATER_VS = TERRAIN_VS

WATER_FS = COMMON + r"""
uniform sampler2D u_mask;
uniform vec2 u_mask_org;
uniform float u_lod;
uniform vec3 u_cam;
bool hiddenLod(vec3 rel) {
    if (u_lod < 0.5) return false;
    vec2 c = floor((rel.xz + u_cam.xz) / 16.0) - u_mask_org;
    if (c.x < 0.0 || c.y < 0.0 || c.x > 255.0 || c.y > 255.0) return false;
    float m = texelFetch(u_mask, ivec2(c), 0).r;
    return u_lod < 1.5 ? m > 0.9 : m > 0.4;     // far terrain under detailed chunks, coarse tiles under both
}
uniform sampler2D u_scene;
uniform sampler2D u_depth;
uniform sampler2DArray u_tex;
uniform vec2 u_screen;
uniform float u_near;
uniform float u_farplane;
uniform vec3 u_sun_col;
uniform float u_far;
uniform mat4 u_vp;
uniform int u_ssr;
in vec2 v_uv;
flat in vec2 v_layers;
in vec3 v_tint;
flat in int v_flags;
in vec3 v_nrm;
in float v_ao;
in vec2 v_light;
in vec3 v_rel;
out vec4 o_col;
uniform sampler2DShadow u_shadow0;
uniform sampler2DShadow u_shadow1;
uniform sampler2DShadow u_shadow2;
uniform int u_ncasc;
uniform vec3 u_sbias;          // depth bias per cascade
uniform vec3 u_stexel;         // texel (uv) per cascade
in vec4 v_sh0;
in vec4 v_sh1;
in vec4 v_sh2;
float pcf(sampler2DShadow sm, vec3 s, float tx, float bias) {
    float r = 0.0;
    for (int i = -1; i <= 1; i++) for (int j = -1; j <= 1; j++)
        r += texture(sm, vec3(s.xy + vec2(i, j) * tx * 0.9, s.z - bias));
    return r / 9.0;
}
bool inside(vec3 s, float m) { return s.x > m && s.x < 1.0 - m && s.y > m && s.y < 1.0 - m && s.z < 1.0; }
// the sun's visibility from the finest cascade holding the point (-1: none)
float shadowAt(float slope) {
    float k = 1.0 + 2.5 * slope;
    vec3 s0 = v_sh0.xyz / v_sh0.w * 0.5 + 0.5;
    if (u_ncasc > 0 && inside(s0, 0.02)) {
        float a = pcf(u_shadow0, s0, u_stexel.x, u_sbias.x * k);
        // fade into the next cascade near the border
        float e = min(min(s0.x, 1.0 - s0.x), min(s0.y, 1.0 - s0.y));
        vec3 s1 = v_sh1.xyz / v_sh1.w * 0.5 + 0.5;
        if (e < 0.08 && u_ncasc > 1 && inside(s1, 0.01)) a = mix(pcf(u_shadow1, s1, u_stexel.y, u_sbias.y * k), a, e / 0.08);
        return a;
    }
    vec3 s1 = v_sh1.xyz / v_sh1.w * 0.5 + 0.5;
    if (u_ncasc > 1 && inside(s1, 0.02)) return pcf(u_shadow1, s1, u_stexel.y, u_sbias.y * k);
    vec3 s2 = v_sh2.xyz / v_sh2.w * 0.5 + 0.5;
    if (u_ncasc > 2 && inside(s2, 0.01)) {
        float a = pcf(u_shadow2, s2, u_stexel.z, u_sbias.z * k);
        float e = min(min(s2.x, 1.0 - s2.x), min(s2.y, 1.0 - s2.y));
        return mix(-1.0, a, smoothstep(0.01, 0.06, e));
    }
    return -1.0;
}

float lin(float z);
// screen-space reflection: march the reflected ray against the depth of the scene drawn so far
vec4 ssr(vec3 p, vec3 r) {
    float t = 0.6;
    vec3 prev = p;
    for (int i = 0; i < 40; i++) {
        vec3 q = p + r * t;
        vec4 c = u_vp * vec4(q, 1.0);
        if (c.w <= 0.0) break;
        vec3 ndc = c.xyz / c.w;
        vec2 uv = ndc.xy * 0.5 + 0.5;
        if (uv.x < 0.0 || uv.x > 1.0 || uv.y < 0.0 || uv.y > 1.0) break;
        float zs = lin(texture(u_depth, uv).r);
        float zq = c.w;
        if (zq > zs + 0.05 && zq < zs + max(2.5, t * 0.25)) {
            // refine between prev and q
            vec3 a = prev, b = q;
            for (int k = 0; k < 5; k++) {
                vec3 m = (a + b) * 0.5;
                vec4 cm = u_vp * vec4(m, 1.0);
                vec2 um = cm.xy / cm.w * 0.5 + 0.5;
                if (cm.w > lin(texture(u_depth, um).r)) b = m; else a = m;
            }
            vec4 cb = u_vp * vec4(b, 1.0);
            vec2 ub = cb.xy / cb.w * 0.5 + 0.5;
            float edge = smoothstep(0.0, 0.08, min(min(ub.x, 1.0 - ub.x), min(ub.y, 1.0 - ub.y)));
            return vec4(texture(u_scene, ub).rgb, edge * (1.0 - float(i) / 40.0));
        }
        prev = q;
        t *= 1.16;
        t += 0.25;
    }
    return vec4(0.0);
}
float lin(float z) { z = z * 2.0 - 1.0; return 2.0 * u_near * u_farplane / (u_farplane + u_near - z * (u_farplane - u_near)); }
float g_fw = 0.0;      // pixel footprint in blocks: octaves finer than it fade out (no distant sparkle)
float wh(vec2 p) {
    float h = 0.0, a = 0.5, f = 0.35;
    vec2 dir = vec2(0.8, 0.6);
    for (int i = 0; i < 4; i++) {
        vec2 q = p * f + dir * u_time * (0.35 + 0.12 * float(i));
        h += a * (1.0 - smoothstep(0.08, 0.3, f * g_fw)) * vnoise(vec3(q, u_time * 0.12 + float(i) * 7.0));
        a *= 0.55; f *= 2.1;
        dir = mat2(0.8, 0.6, -0.6, 0.8) * dir;
    }
    return h;
}
vec2 waveGrad(vec2 p) {
    float e = 0.12;
    float h0 = wh(p);
    return vec2(wh(p + vec2(e, 0.0)) - h0, wh(p + vec2(0.0, e)) - h0) / e * 0.22;
}
void main() {
    if (hiddenLod(v_rel)) discard;
    vec3 wp = v_rel + u_cam;
    vec3 n = normalize(v_nrm);
    bool top = n.y > 0.5;
    if (top) {
        vec2 fw = fwidth(wp.xz);
        g_fw = max(fw.x, fw.y);
        vec2 g = waveGrad(wp.xz);
        n = normalize(vec3(-g.x, 1.0, -g.y));
    }
    float d = length(v_rel);
    vec3 v = v_rel / max(d, 1e-3);
    vec2 sc = gl_FragCoord.xy / u_screen;
    vec2 off = n.xz * 0.035 * clamp(6.0 / (d + 1.0), 0.1, 1.0);
    float zs = lin(texture(u_depth, sc + off).r);
    float zw = lin(gl_FragCoord.z);
    if (zs < zw) { off = vec2(0.0); zs = lin(texture(u_depth, sc).r); }
    float th = max(zs - zw, 0.0);
    vec3 refr = texture(u_scene, sc + off).rgb;
    vec3 wc = pow(v_tint, vec3(2.2));
    vec3 absorb = vec3(0.45, 0.09, 0.055) * (1.6 - wc);
    vec3 ext = exp(-absorb * th);
    vec3 scatter = wc * 0.18 * (0.25 + 0.75 * u_day) * v_light.x;
    vec3 under = refr * ext + scatter * (1.0 - ext);
    vec3 r = reflect(v, n);
    r.y = abs(r.y);
    vec3 refl = skyColor(r) * v_light.x + vec3(0.002);
    if (top && u_ssr > 0) {
        vec4 sr = ssr(v_rel + n * 0.02, normalize(r));
        refl = mix(refl, sr.rgb, sr.a);
    }
    float cosT = clamp(dot(-v, n), 0.0, 1.0);
    float fr = 0.02 + 0.98 * pow(1.0 - cosT, 5.0);
    float sh = shadowAt(0.2);
    if (sh < 0.0) sh = smoothstep(0.55, 0.95, v_light.x);
    vec3 h = normalize(u_sun - v);
    float sp = mix(600.0, 90.0, clamp(g_fw * 0.25, 0.0, 1.0));
    float spec = pow(max(dot(n, h), 0.0), sp) * sp * 0.1 + pow(max(dot(n, h), 0.0), 60.0) * 0.6;
    vec3 c = mix(under, refl, top ? fr : fr * 0.5) + u_sun_col * spec * sh * (top ? 1.0 : 0.0);
    c = mix(c, fogColorL(v), fogAmount(v_rel, u_cam.y));
    float edge = smoothstep(u_far * 0.82, u_far, length(v_rel.xz));
    if (edge > 0.0) c = mix(c, skyColor(vec3(v.x, max(v.y, 0.0), v.z)), edge);
    o_col = vec4(c, 1.0);
}
"""

QUAD_VS = r"""
#version 330 core
out vec2 v_p;
void main() {
    vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
    v_p = p * 2.0 - 1.0;
    gl_Position = vec4(v_p, 1.0, 1.0);
}
"""

SKY_FS = COMMON + r"""
uniform mat4 u_inv_vp;
uniform vec3 u_cam;
uniform float u_clouds;
uniform vec3 u_suncol_c;
in vec2 v_p;
out vec4 o_col;
void main() {
    vec4 a = u_inv_vp * vec4(v_p, 1.0, 1.0);
    vec3 d = normalize(a.xyz / a.w);
    vec3 c = skyLut(d);
    // sun and moon discs
    float sd = dot(d, u_sun);
    c += vec3(1.0, 0.92, 0.8) * 40.0 * smoothstep(0.99955, 0.99975, sd) * smoothstep(-0.05, 0.02, u_sun.y + 0.02);
    float md = dot(d, -u_sun);
    c += vec3(0.75, 0.8, 0.9) * 1.6 * smoothstep(0.99935, 0.9996, md);
    // stars
    if (d.y > 0.0) {
        vec3 sp = d * 420.0;
        float st = step(0.9985, hash13(floor(sp)));
        c += vec3(0.9, 0.95, 1.0) * st * 0.6 * (1.0 - u_day) * smoothstep(0.0, 0.2, d.y);
    }
    // (27/11) the clouds: their own pass after the terrain (CLOUD_FS), in front of the mountains too
#ifdef FAST
    o_col = vec4(finish(c), 1.0);
#else
    o_col = vec4(c, 1.0);
#endif
}
"""

LUT_FS = COMMON + r"""
in vec2 v_p;
out vec4 o_col;
void main() {
    vec2 uv = v_p * 0.5 + 0.5;
    float az = (uv.x - 0.5) * 2.0 * PI;
    float t = uv.y * 2.0 - 1.0;
    float el = sign(t) * t * t * PI * 0.5;
    vec3 d = vec3(cos(el) * cos(az), sin(el), cos(el) * sin(az));
    vec3 c = skyColorFull(vec3(d.x, max(d.y, 0.0), d.z));
    if (d.y < 0.0) c = mix(c, skyColorFull(vec3(d.x, 0.0, d.z)) * 0.5, smoothstep(0.0, 0.3, -d.y));
    o_col = vec4(c, 1.0);
}
"""

POST_FS = r"""
#version 330 core
uniform sampler2D u_hdr;
uniform sampler2D u_depthtex;
uniform int u_ssao;
uniform float u_near;
uniform float u_farplane;
uniform float u_proj11;        // projection [1][1] (focal length)
uniform float u_exposure;
uniform float u_bloom;
uniform float u_contrast;
uniform float u_saturation;
in vec2 v_p;
out vec4 o_col;
vec3 aces(vec3 x) { return clamp((x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14), 0.0, 1.0); }
float linz(float z) { z = z * 2.0 - 1.0; return 2.0 * u_near * u_farplane / (u_farplane + u_near - z * (u_farplane - u_near)); }
float hashp(vec2 p) { vec3 p3 = fract(vec3(p.xyx) * .1031); p3 += dot(p3, p3.yzx + 33.33); return fract((p3.x + p3.y) * p3.z); }
// (26/11) screen-space ambient occlusion from the depth: samples on a disc of ~0.8 block around the point
float ssao(vec2 uv) {
    float z0 = linz(texture(u_depthtex, uv).r);
    if (z0 > u_farplane * 0.9) return 1.0;
    vec2 res = vec2(textureSize(u_depthtex, 0));
    float rad = clamp(0.8 * u_proj11 / z0 * 0.5, 2.0 / res.y, 0.08);   // 0.8 block in uv
    float a = hashp(gl_FragCoord.xy) * 6.2831;
    float occ = 0.0;
    for (int i = 0; i < 12; i++) {
        float t = (float(i) + 0.5) / 12.0;
        float ang = a + float(i) * 2.39996;
        vec2 o = vec2(cos(ang), sin(ang)) * rad * sqrt(t) * vec2(res.y / res.x, 1.0);
        float z = linz(texture(u_depthtex, uv + o).r);
        float dz = z0 - z;                                   // > 0: the sample is in front
        occ += smoothstep(0.05, 0.6, dz) * (1.0 - smoothstep(1.2, 3.0, dz));
    }
    // (27/11) none far away: a few pixels per block there, its noise was grain
    return 1.0 - occ / 12.0 * 0.85 * (1.0 - smoothstep(40.0, 120.0, z0));
}
void main() {
    vec2 uv = v_p * 0.5 + 0.5;
    vec3 c = texture(u_hdr, uv).rgb * u_exposure;
    if (u_ssao > 0) c *= ssao(uv);
    // a touch of bloom: the bright neighbours ((11/12) only when on: 25 reads per pixel)
    if (u_bloom > 0.0) {
        vec2 px = 1.0 / vec2(textureSize(u_hdr, 0));
        vec3 bl = vec3(0.0);
        for (int i = -2; i <= 2; i++) for (int j = -2; j <= 2; j++) {
            vec3 s = texture(u_hdr, uv + vec2(i, j) * px * 2.5).rgb * u_exposure;
            bl += max(s - 1.2, 0.0);
        }
        c += bl / 25.0 * 0.35 * u_bloom;
    }
    c = aces(c);
    c = pow(c, vec3(1.0 / 2.2));
    // grading: a soft S-curve around the mid grey, saturation
    c = clamp(c, 0.0, 1.0);
    c = mix(c, c * c * (3.0 - 2.0 * c), 0.25 * u_contrast);
    float l = dot(c, vec3(0.299, 0.587, 0.114));
    c = mix(vec3(l), c, 1.12 * u_saturation);
    float vig = 1.0 - 0.22 * pow(length(v_p * vec2(0.9, 1.0)) * 0.72, 2.2);
    o_col = vec4(c * vig, 1.0);
}
"""

FXAA_FS = r"""
#version 330 core
uniform sampler2D u_ldr;
in vec2 v_p;
out vec4 o_col;
// FXAA 3.11-style (luma edges, one search step each way)
float lum(vec3 c) { return dot(c, vec3(0.299, 0.587, 0.114)); }
void main() {
    vec2 uv = v_p * 0.5 + 0.5;
    vec2 px = 1.0 / vec2(textureSize(u_ldr, 0));
    vec3 cM = texture(u_ldr, uv).rgb;
    float lM = lum(cM);
    float lN = lum(texture(u_ldr, uv + vec2(0.0, px.y)).rgb), lS = lum(texture(u_ldr, uv - vec2(0.0, px.y)).rgb);
    float lE = lum(texture(u_ldr, uv + vec2(px.x, 0.0)).rgb), lW = lum(texture(u_ldr, uv - vec2(px.x, 0.0)).rgb);
    float mn = min(lM, min(min(lN, lS), min(lE, lW))), mx = max(lM, max(max(lN, lS), max(lE, lW)));
    float range = mx - mn;
    if (range < max(0.0312, mx * 0.125)) { o_col = vec4(cM, 1.0); return; }
    float lNW = lum(texture(u_ldr, uv + vec2(-px.x, px.y)).rgb), lNE = lum(texture(u_ldr, uv + px).rgb);
    float lSW = lum(texture(u_ldr, uv - px).rgb), lSE = lum(texture(u_ldr, uv + vec2(px.x, -px.y)).rgb);
    vec2 dir = vec2(-((lNW + lNE) - (lSW + lSE)), ((lNW + lSW) - (lNE + lSE)));
    float red = max((lNW + lNE + lSW + lSE) * 0.03125, 0.0078125);
    float rcp = 1.0 / (min(abs(dir.x), abs(dir.y)) + red);
    dir = clamp(dir * rcp, -8.0, 8.0) * px;
    vec3 a = 0.5 * (texture(u_ldr, uv + dir * (1.0 / 3.0 - 0.5)).rgb + texture(u_ldr, uv + dir * (2.0 / 3.0 - 0.5)).rgb);
    vec3 b = a * 0.5 + 0.25 * (texture(u_ldr, uv - dir * 0.5).rgb + texture(u_ldr, uv + dir * 0.5).rgb);
    float lb = lum(b);
    o_col = vec4((lb < mn || lb > mx) ? a : b, 1.0);
}
"""


# (27/11) the clouds as their own pass over the scene (HDR), before the tone mapping: a slab 190…262 marched from the
# camera to the terrain (its depth) — seen in front of the mountains, from above, from inside
CLOUD_FS = COMMON + r"""
uniform mat4 u_inv_vp;
uniform vec3 u_cam;
uniform vec3 u_fwd;
uniform float u_clouds;
uniform vec3 u_suncol_c;
uniform sampler2D u_depth;
uniform float u_near;
uniform float u_farplane;
in vec2 v_p;
out vec4 o_col;
float lin(float z) { z = z * 2.0 - 1.0; return 2.0 * u_near * u_farplane / (u_farplane + u_near - z * (u_farplane - u_near)); }
float cloudDensity(vec3 p) {
    vec3 q = p * vec3(0.0032, 0.0055, 0.0032) + vec3(u_time * 0.004, 0.0, u_time * 0.0016);
    float base = fbm(q);
    float cov = 0.66 - 0.14 * u_clouds;
    float h = clamp((p.y - 190.0) / 70.0, 0.0, 1.0);
    float shape = smoothstep(0.0, 0.25, h) * smoothstep(1.0, 0.45, h);
    float det = vnoise(p * 0.03 + vec3(u_time * 0.02, 0.0, 0.0)) * 0.12;
    return clamp((base - det - cov) * 5.0, 0.0, 1.0) * shape;
}
void main() {
    vec4 a = u_inv_vp * vec4(v_p, 1.0, 1.0);
    vec3 d = normalize(a.xyz / a.w);
    vec2 uv = v_p * 0.5 + 0.5;
    float zd = texture(u_depth, uv).r;
    float ts = zd >= 0.99999 ? 1e9 : lin(zd) / max(dot(d, u_fwd), 1e-3);
    const float Y0 = 190.0, Y1 = 262.0;
    float t0, t1;
    if (abs(d.y) < 1e-4) {
        if (u_cam.y < Y0 || u_cam.y > Y1) { o_col = vec4(0.0, 0.0, 0.0, 1.0); return; }
        t0 = 0.0; t1 = 6000.0;
    } else {
        float ta = (Y0 - u_cam.y) / d.y, tb = (Y1 - u_cam.y) / d.y;
        t0 = max(min(ta, tb), 0.0);
        t1 = max(ta, tb);
    }
    t1 = min(t1, min(ts, 6000.0));
    if (t1 <= t0) { o_col = vec4(0.0, 0.0, 0.0, 1.0); return; }
    const int N = 28;
    float dt = (t1 - t0) / float(N);
    float tr = 1.0;
    vec3 sc = vec3(0.0);
    float jit = hash12(gl_FragCoord.xy);
    vec3 ambc = skyColor(vec3(0.0, 1.0, 0.0)) * 1.4 + vec3(0.002);
    float ph = mix(0.8, 2.6, pow(max(dot(d, u_sun), 0.0), 6.0));
    for (int i = 0; i < N; i++) {
        vec3 p = u_cam + d * (t0 + (float(i) + jit) * dt);
        float den = cloudDensity(p);
        if (den > 0.001) {
            float l = cloudDensity(p + u_sun * 18.0);
            float beer = exp(-l * 2.2) * (1.0 - exp(-den * 4.0));
            vec3 li = u_suncol_c * beer * ph + ambc * 0.9;
            float a2 = 1.0 - exp(-den * dt * 0.045);
            sc += tr * a2 * li;
            tr *= 1.0 - a2;
            if (tr < 0.02) break;
        }
    }
    // far away they fade into the haze
    float fade = exp(-t0 * 0.00016);
    if (u_cam.y < Y0 || u_cam.y > Y1) fade *= smoothstep(0.0, 0.06, abs(d.y));
    o_col = vec4(sc * fade, mix(1.0, tr, fade));
}
"""


# (11/12) the clouds are worked out at half the resolution (4 × fewer pixels), then laid over the scene with this
COMPOSITE_FS = r"""
#version 330 core
uniform sampler2D u_src;
in vec2 v_p;
out vec4 o_col;
void main() {
    o_col = texture(u_src, v_p * 0.5 + 0.5);
}
"""


# (11/12) the terrain's opaque faces (stone, dirt, grass tops…): the same shader without any discard, so that the card
# skips the pixels hidden behind before working them out; cut-out faces (leaves, plants, glass) keep TERRAIN_FS
TERRAIN_FS_OPAQUE = TERRAIN_FS.replace("#version 330 core", "#version 330 core\n#define OPAQUE", 1)

# (11/12) the fog's colour per direction (fogColor), once per frame into a panorama read by fogColorL
FOGLUT_FS = COMMON + r"""
uniform vec3 u_sun_col;
in vec2 v_p;
out vec4 o_col;
void main() {
    vec2 uv = v_p * 0.5 + 0.5;
    float az = (uv.x - 0.5) * 2.0 * PI;
    float t = uv.y * 2.0 - 1.0;
    float el = sign(t) * t * t * PI * 0.5;
    vec3 d = vec3(cos(el) * cos(az), sin(el), cos(el) * sin(az));
    o_col = vec4(fogColor(d, u_sun_col), 1.0);
}
"""


# ── (12/12) the Fast rendering (like the game's Fast graphics): drawn straight into the screen, 8 bits a channel, the
# tone mapping and the grading done by each shader — no HDR image, no post pass, no FXAA, no copy of the screen for
# the water, no shadows, no volumetric clouds ─────────────────────────────────────────────────────────────────────
FINISH = r"""
uniform float u_exposure;
uniform float u_contrast;
uniform float u_saturation;
uniform vec2 u_screen;
uniform vec2 u_fog_uv;          // (12/12) the fog's colour: the one at the centre of the view (one per frame)
vec3 finish(vec3 c) {
    c *= u_exposure;
    c = clamp((c * (2.51 * c + 0.03)) / (c * (2.43 * c + 0.59) + 0.14), 0.0, 1.0);
    c = pow(c, vec3(1.0 / 2.2));
    c = mix(c, c * c * (3.0 - 2.0 * c), 0.25 * u_contrast);
    float l = dot(c, vec3(0.299, 0.587, 0.114));
    c = mix(vec3(l), c, 1.12 * u_saturation);
    vec2 vp = gl_FragCoord.xy / u_screen * 2.0 - 1.0;
    return c * (1.0 - 0.22 * pow(length(vp * vec2(0.9, 1.0)) * 0.72, 2.2));
}
"""


def _fast(src, opaque=False):
    head = "#version 330 core\n#define FAST\n" + ("#define OPAQUE\n" if opaque else "")
    i = src.index("#version 330 core\n")
    rest = src[i + len("#version 330 core\n"):]
    # FINISH after COMMON's first declarations (it needs nothing from them): right after the version line
    # (12/12) the fog of one colour (the game's Fast fog): the same texel for every pixel
    rest = rest.replace("fogColorL(vd)", "texture(u_foglut, u_fog_uv).rgb").replace(
        "fogColorL(v)", "texture(u_foglut, u_fog_uv).rgb")
    return src[:i] + head + FINISH + rest


TERRAIN_FS_FAST = _fast(TERRAIN_FS)
TERRAIN_FS_FAST_OPAQUE = _fast(TERRAIN_FS, opaque=True)
SKY_FS_FAST = _fast(SKY_FS)

WATER_FS_FAST = _fast(COMMON + r"""
uniform sampler2D u_mask;
uniform vec2 u_mask_org;
uniform float u_lod;
uniform vec3 u_cam;
bool hiddenLod(vec3 rel) {
    if (u_lod < 0.5) return false;
    vec2 c = floor((rel.xz + u_cam.xz) / 16.0) - u_mask_org;
    if (c.x < 0.0 || c.y < 0.0 || c.x > 255.0 || c.y > 255.0) return false;
    float m = texelFetch(u_mask, ivec2(c), 0).r;
    return u_lod < 1.5 ? m > 0.9 : m > 0.4;
}
uniform vec3 u_sun_col;
uniform float u_far;
in vec3 v_tint;
in vec3 v_nrm;
in vec2 v_light;
in vec3 v_rel;
out vec4 o_col;
// the water of the Fast rendering: see-through (blended over what is behind), the sky in it, small moving ripples
void main() {
    if (hiddenLod(v_rel)) discard;
    vec3 n = normalize(v_nrm);
    bool top = n.y > 0.5;
    float d = length(v_rel);
    vec3 v = v_rel / max(d, 1e-3);
    if (top) {
        vec3 w = v_rel + u_cam;
        float t = u_time;
        n = normalize(vec3(0.035 * sin(w.x * 0.9 + t * 1.3) + 0.025 * sin((w.x + w.z) * 0.55 + t * 0.8), 1.0,
                           0.035 * sin(w.z * 0.8 + t * 1.1) + 0.025 * sin((w.z - w.x) * 0.5 + t * 0.9)));
    }
    vec3 wc = pow(v_tint, vec3(2.2));
    vec3 r = reflect(v, n);
    r.y = abs(r.y);
    vec3 refl = skyColor(r) * v_light.x + vec3(0.002);
    float cosT = clamp(dot(-v, n), 0.0, 1.0);
    float fr = 0.02 + 0.98 * pow(1.0 - cosT, 5.0);
    vec3 body = wc * (0.05 + 0.22 * u_day) * (0.3 + 0.7 * v_light.x);
    float sh = smoothstep(0.55, 0.95, v_light.x);
    vec3 h = normalize(u_sun - v);
    float spec = pow(max(dot(n, h), 0.0), 140.0) * 1.6;
    vec3 c = mix(body, refl, top ? fr : fr * 0.5) + u_sun_col * spec * sh * (top ? 1.0 : 0.0);
    c = mix(c, fogColorL(v), fogAmount(v_rel, u_cam.y));
    float edge = smoothstep(u_far * 0.82, u_far, length(v_rel.xz));
    if (edge > 0.0) c = mix(c, skyColor(vec3(v.x, max(v.y, 0.0), v.z)), edge);
    float a = top ? mix(0.66, 0.95, fr) : 0.78;
    o_col = vec4(finish(c), mix(a, 1.0, edge));
}
""")


def mdi(src):
    """(12/12) a terrain / water / shadow shader for the draws of many chunks at once (View3DGL._draw_mdi): each
    chunk's offset (origin − camera) and level from a per-draw attribute (location 5, x y z, level) instead of the
    uniforms u_offset / u_lod."""
    if "uniform vec3 u_offset;" in src:
        src = src.replace("uniform vec3 u_offset;", "layout(location = 5) in vec4 a_chunk;\nflat out float v_lod;\n"
                          "#define u_offset (a_chunk.xyz)", 1)
        i = src.index("void main() {") + len("void main() {")
        src = src[:i] + "\n    v_lod = a_chunk.w;" + src[i:]
    if "uniform float u_lod;" in src:
        src = src.replace("uniform float u_lod;", "flat in float v_lod;\n#define u_lod v_lod", 1)
    return src


# ── (12/12) the overlays (view3d_hud's cards) drawn over the image: one textured rectangle each ───────────────────────
HUD_VS = r"""
#version 330 core
uniform vec4 u_rect;          // x, y (bottom left), width, height in clip space
out vec2 v_uv;
void main() {
    const vec2 P[6] = vec2[](vec2(0.0, 0.0), vec2(1.0, 0.0), vec2(1.0, 1.0), vec2(0.0, 0.0), vec2(1.0, 1.0),
                             vec2(0.0, 1.0));
    vec2 c = P[gl_VertexID];
    v_uv = vec2(c.x, 1.0 - c.y);
    gl_Position = vec4(u_rect.xy + c * u_rect.zw, 0.0, 1.0);
}
"""

HUD_FS = r"""
#version 330 core
uniform sampler2D u_tex;
uniform float u_alpha;
in vec2 v_uv;
out vec4 o_col;
void main() {
    vec4 c = texture(u_tex, v_uv);
    o_col = vec4(c.rgb, c.a * u_alpha);
}
"""


# ── (12/12) AMD FidelityFX Super Resolution 1 (MIT licence, © Advanced Micro Devices): a smaller 3D image enlarged with
# its edges kept sharp (EASU), then sharpened (RCAS) — instead of a plain filtered enlargement (Render scale < 100 %).
# A GLSL port of ffx_fsr1.h's EASU and RCAS (FP32 path) ─────────────────────────────────────────────────────────────
FSR_EASU_FS = r"""
#version 330 core
uniform sampler2D u_src;      // the small image (tone mapped)
uniform vec4 u_con0;          // in / out, 0.5 * in / out - 0.5
uniform vec4 u_con1;          // 1 / in size (x, y, x, -y)
uniform vec4 u_con2;
uniform vec4 u_con3;
out vec4 o_col;
vec3 tap(vec2 p) { return textureLod(u_src, p, 0.0).rgb; }
float lum(vec3 c) { return c.b * 0.5 + (c.r * 0.5 + c.g); }
void setF(inout vec2 dir, inout float len, float w, float lA, float lB, float lC, float lD, float lE) {
    float lenX = max(abs(lD - lC), abs(lC - lB));
    float dirX = lD - lB;
    dir.x += dirX * w;
    lenX = lenX > 0.0 ? clamp(abs(dirX) / lenX, 0.0, 1.0) : 0.0;
    lenX *= lenX;
    len += lenX * w;
    float lenY = max(abs(lE - lC), abs(lC - lA));
    float dirY = lE - lA;
    dir.y += dirY * w;
    lenY = lenY > 0.0 ? clamp(abs(dirY) / lenY, 0.0, 1.0) : 0.0;
    lenY *= lenY;
    len += lenY * w;
}
void tapF(inout vec3 aC, inout float aW, vec2 off, vec2 dir, vec2 len, float lob, float clp, vec3 c) {
    vec2 v = vec2(dot(off, dir), dot(off, vec2(-dir.y, dir.x)));
    v *= len;
    float d2 = min(dot(v, v), clp);
    float wB = 0.4 * d2 - 1.0;
    float wA = lob * d2 - 1.0;
    wB *= wB;
    wA *= wA;
    wB = 1.5625 * wB - 0.5625;
    float w = wB * wA;
    aW += w;
    aC += w * c;
}
void main() {
    vec2 ip = floor(gl_FragCoord.xy);
    vec2 pp = ip * u_con0.xy + u_con0.zw;
    vec2 fp = floor(pp);
    pp -= fp;
    vec2 p0 = fp * u_con1.xy + u_con1.zw;
    vec2 p1 = p0 + u_con2.xy;
    vec2 p2 = p0 + u_con2.zw;
    vec2 p3 = p0 + u_con3.xy;
    vec4 off = vec4(-0.5, 0.5, -0.5, 0.5) * u_con1.xxyy;
    //    b c
    //  e f g h
    //  i j k l
    //    n o
    vec3 bC = tap(p0 + off.xw); float bL = lum(bC);
    vec3 cC = tap(p0 + off.yw); float cL = lum(cC);
    vec3 iC = tap(p1 + off.xw); float iL = lum(iC);
    vec3 jC = tap(p1 + off.yw); float jL = lum(jC);
    vec3 fC = tap(p1 + off.yz); float fL = lum(fC);
    vec3 eC = tap(p1 + off.xz); float eL = lum(eC);
    vec3 kC = tap(p2 + off.xw); float kL = lum(kC);
    vec3 lC = tap(p2 + off.yw); float lL = lum(lC);
    vec3 hC = tap(p2 + off.yz); float hL = lum(hC);
    vec3 gC = tap(p2 + off.xz); float gL = lum(gC);
    vec3 oC = tap(p3 + off.yz); float oL = lum(oC);
    vec3 nC = tap(p3 + off.xz); float nL = lum(nC);
    vec2 dir = vec2(0.0);
    float len = 0.0;
    setF(dir, len, (1.0 - pp.x) * (1.0 - pp.y), bL, eL, fL, gL, jL);
    setF(dir, len, pp.x * (1.0 - pp.y), cL, fL, gL, hL, kL);
    setF(dir, len, (1.0 - pp.x) * pp.y, fL, iL, jL, kL, nL);
    setF(dir, len, pp.x * pp.y, gL, jL, kL, lL, oL);
    vec2 dir2 = dir * dir;
    float dirR = dir2.x + dir2.y;
    bool zro = dirR < (1.0 / 32768.0);
    dirR = zro ? 1.0 : inversesqrt(dirR);
    dir.x = zro ? 1.0 : dir.x;
    dir *= vec2(dirR);
    len = len * 0.5;
    len *= len;
    float stretch = dot(dir, dir) / max(abs(dir.x), abs(dir.y));
    vec2 len2 = vec2(1.0 + (stretch - 1.0) * len, 1.0 - 0.5 * len);
    float lob = 0.5 - 0.29 * len;
    float clp = 1.0 / lob;
    vec3 min4 = min(min(fC, gC), min(jC, kC));
    vec3 max4 = max(max(fC, gC), max(jC, kC));
    vec3 aC = vec3(0.0);
    float aW = 0.0;
    tapF(aC, aW, vec2(0.0, -1.0) - pp, dir, len2, lob, clp, bC);
    tapF(aC, aW, vec2(1.0, -1.0) - pp, dir, len2, lob, clp, cC);
    tapF(aC, aW, vec2(-1.0, 1.0) - pp, dir, len2, lob, clp, iC);
    tapF(aC, aW, vec2(0.0, 1.0) - pp, dir, len2, lob, clp, jC);
    tapF(aC, aW, vec2(0.0, 0.0) - pp, dir, len2, lob, clp, fC);
    tapF(aC, aW, vec2(-1.0, 0.0) - pp, dir, len2, lob, clp, eC);
    tapF(aC, aW, vec2(1.0, 1.0) - pp, dir, len2, lob, clp, kC);
    tapF(aC, aW, vec2(2.0, 1.0) - pp, dir, len2, lob, clp, lC);
    tapF(aC, aW, vec2(2.0, 0.0) - pp, dir, len2, lob, clp, hC);
    tapF(aC, aW, vec2(1.0, 0.0) - pp, dir, len2, lob, clp, gC);
    tapF(aC, aW, vec2(1.0, 2.0) - pp, dir, len2, lob, clp, oC);
    tapF(aC, aW, vec2(0.0, 2.0) - pp, dir, len2, lob, clp, nC);
    o_col = vec4(min(max4, max(min4, aC / aW)), 1.0);
}
"""

FSR_RCAS_FS = r"""
#version 330 core
uniform sampler2D u_src;      // the enlarged image
uniform float u_sharp;        // exp2(-stops): 1 the sharpest
out vec4 o_col;
float lum(vec3 c) { return c.b * 0.5 + (c.r * 0.5 + c.g); }
void main() {
    ivec2 sz = textureSize(u_src, 0) - 1;
    ivec2 ip = ivec2(gl_FragCoord.xy);
    vec3 b = texelFetch(u_src, clamp(ip + ivec2(0, -1), ivec2(0), sz), 0).rgb;
    vec3 d = texelFetch(u_src, clamp(ip + ivec2(-1, 0), ivec2(0), sz), 0).rgb;
    vec3 e = texelFetch(u_src, clamp(ip, ivec2(0), sz), 0).rgb;
    vec3 f = texelFetch(u_src, clamp(ip + ivec2(1, 0), ivec2(0), sz), 0).rgb;
    vec3 h = texelFetch(u_src, clamp(ip + ivec2(0, 1), ivec2(0), sz), 0).rgb;
    float bL = lum(b), dL = lum(d), eL = lum(e), fL = lum(f), hL = lum(h);
    // noise detection: less sharpening on noise
    float nz = 0.25 * bL + 0.25 * dL + 0.25 * fL + 0.25 * hL - eL;
    float rng = max(max(max(bL, dL), max(eL, max(fL, hL))) - min(min(bL, dL), min(eL, min(fL, hL))), 1e-5);
    nz = clamp(abs(nz) / rng, 0.0, 1.0);
    nz = -0.5 * nz + 1.0;
    vec3 mn4 = min(min(b, d), min(f, h));
    vec3 mx4 = max(max(b, d), max(f, h));
    vec3 hitMin = mn4 / max(4.0 * mx4, vec3(1e-5));
    vec3 hitMax = (1.0 - mx4) / min(4.0 * mn4 - 4.0, vec3(-1e-5));
    vec3 lobeRGB = max(-hitMin, hitMax);
    float lobe = max(-(0.25 - 1.0 / 16.0), min(max(lobeRGB.r, max(lobeRGB.g, lobeRGB.b)), 0.0)) * u_sharp;
    lobe *= nz;
    float rcpL = 1.0 / (4.0 * lobe + 1.0);
    o_col = vec4(clamp((lobe * (b + d + h + f) + e) * rcpL, 0.0, 1.0), 1.0);
}
"""
