# Origa — shape paper inside Blender, with first-class tools for money
# Turns one flat sheet into folded, rolled, curled, arched, waving or crumpled
# paper. Built-in banknote sizes (Dollar, Naira, Euro, Pound), flying-bill and
# rolled-cash presets, and a Money Rain generator — plus receipts, letters,
# posters, scrolls and anything else sheet-like.
# Everything stays live: change a slider, the sheet rebuilds. Paper length is
# preserved along the bend axis, so folds and rolls behave like real paper.
#
# SPDX-License-Identifier: GPL-3.0-or-later

bl_info = {
    "name": "Origa",
    "author": "Kingsley Mkpandiok",
    "version": (0, 8, 4),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar > Origa  |  Add > Mesh > Paper Sheet",
    "description": "Turn a plane mesh into paper: fold, roll, curl, arch, wave, crumple. Made for money: banknote sizes, flying & rolled cash, Money Rain",
    "category": "Add Mesh",
}

import math
import random

import bpy
from bpy.app.handlers import persistent
from bpy.props import (BoolProperty, EnumProperty, FloatProperty,
                       IntProperty, PointerProperty, StringProperty)
from mathutils import Vector, noise

_SUSPEND = False  # batch property edits without rebuilding each time


# --------------------------------------------------------------------------
# Sheet sizes (width:height ratios of real things)
# --------------------------------------------------------------------------
SIZES = {
    "USD":    ("US Dollar",    156.0, 66.0),
    "NAIRA":  ("Naira",        151.0, 78.0),
    "EURO":   ("Euro (€50)",   140.0, 77.0),
    "GBP":    ("Pound (£20)",  139.0, 73.0),
    "JPY":    ("Yen",          160.0, 76.0),
    "GHS":    ("Cedi",         145.0, 70.0),
    "KES":    ("Kenyan Shilling", 157.0, 76.0),
    "ZAR":    ("Rand",         150.0, 70.0),
    "INR":    ("Rupee",        150.0, 66.0),
    "CNY":    ("Chinese Yuan", 155.0, 77.0),
    "A4":     ("A4 Paper",     297.0, 210.0),
    "SQUARE": ("Square",       150.0, 150.0),
    "RECEIPT": ("Receipt",     240.0, 80.0),
    "RECEIPT_LONG": ("Long Receipt", 560.0, 80.0),
    "CARD":   ("Playing Card", 88.9, 63.5),
    "STICKY": ("Sticky Note",  76.0, 76.0),
    "TICKET": ("Ticket",       150.0, 55.0),
}


def _apply_size(p):
    if p.size_preset == "CUSTOM":
        return
    _, w, h = SIZES[p.size_preset]
    p["width"] = p.length * h / w


# --------------------------------------------------------------------------
# Core maths
# --------------------------------------------------------------------------
def _smooth(x):
    x = min(1.0, max(0.0, x))
    return x * x * (3.0 - 2.0 * x)


def _roll_angle(t, r0, gap, rmin):
    """Angle turned after travelling t along an Archimedean spiral that starts
    at radius r0 and tightens by `gap` per turn."""
    if t <= 0.0:
        return 0.0
    b = max(gap, 1e-6) / (2.0 * math.pi)
    # spiral reaches rmin at phi_c
    phi_c = max((r0 - rmin) / b, 0.0)
    t_c = r0 * phi_c - 0.5 * b * phi_c * phi_c
    if t < t_c:
        return (r0 - math.sqrt(max(r0 * r0 - 2.0 * b * t, 0.0))) / b
    return phi_c + (t - t_c) / max(rmin, 1e-4)


def _arch_segments(L, p):
    """Arc-length segments (length, theta_from, theta_to) for a run of tall
    rounded arches: rise, up, round over, down, round under, ... settle flat."""
    r = max(p.arch_width * L * 0.5, 1e-4)
    lean = math.radians(p.arch_lean)
    up = math.pi / 2 - lean
    down = up - math.pi
    segs = [(p.arch_start * L, 0.0, 0.0)]           # flat lead-in
    segs.append((r * up, 0.0, up))                    # rise
    for k in range(p.arch_count):
        h = max(p.arch_height * L * (p.arch_decay ** k), 0.0)
        segs.append((h, up, up))                      # straight up
        segs.append((math.pi * r, up, down))          # round over the top
        segs.append((h, down, down))                  # straight down
        if k < p.arch_count - 1:
            segs.append((math.pi * r, down, up))      # round under
    segs.append((r * abs(down), down, 0.0))           # settle back to flat
    return segs


def _arch_theta(s, L, p):
    pos = 0.0
    for length, a, b in _arch_segments(L, p):
        if s <= pos + length:
            t = (s - pos) / length if length > 1e-9 else 1.0
            return a + (b - a) * t
        pos += length
    return 0.0


def _fit_radius(r0, gap, rmin, span):
    """Grow the roll's outer radius just enough that all the rolled paper fits
    in a spiral down to the core, so turns never land on top of each other."""
    b = max(gap, 1e-6) / (2.0 * math.pi)
    return max(r0, math.sqrt(rmin * rmin + 2.0 * b * span))


def _theta(s, L, p, phase, rad_k=1.0):
    """Tangent angle of the paper's centre-line at arc length s."""
    th = 0.0

    # Wave / flutter (flying money)
    if p.wave_amount:
        th += math.radians(p.wave_amount) * math.sin(
            2.0 * math.pi * p.wave_count * s / L + phase)

    # Folds / creases
    n = p.fold_count
    if n and p.fold_angle:
        a = math.radians(p.fold_angle)
        w = max(p.crease_softness * L / (n + 1), 1e-4)
        for i in range(1, n + 1):
            s0 = L * i / (n + 1) + p.fold_offset * L / (n + 1)
            if p.fold_style == "ACCORDION":
                sign = 1.0 if i % 2 else -1.0
            else:
                sign = 1.0
            if p.fold_flip:
                sign = -sign
            th += sign * a * _smooth((s - s0) / w + 0.5)

    # Curled edges (both ends lift)
    if p.edge_curl:
        e = max(p.edge_curl_size * L, 1e-4)
        c = math.radians(p.edge_curl)
        if s < e:
            th -= c * (1.0 - s / e) ** 2
        if s > L - e:
            th += c * ((s - (L - e)) / e) ** 2

    # Separate curl at each end (receipt tops, lifted tails)
    if p.curl_start:
        e = max(p.curl_start_size * L, 1e-4)
        if s < e:
            th -= math.radians(p.curl_start) * (1.0 - s / e) ** 2
    if p.curl_end:
        e = max(p.curl_end_size * L, 1e-4)
        if s > L - e:
            th += math.radians(p.curl_end) * ((s - (L - e)) / e) ** 2

    # Lift: the sheet turns and stands up partway along
    if p.lift_angle:
        w = max(p.lift_softness * L, 1e-4)
        th += math.radians(p.lift_angle) * _smooth((s - p.lift_at * L) / w + 0.5)

    # Arches: tall standing loops (receipt piling up)
    if p.arch_count:
        th += _arch_theta(s, L, p)

    # Roll (scroll / rolled cash)
    if p.roll_amount > 0.0:
        r0 = p.roll_radius * rad_k
        # layers can never sit closer than the paper is thick
        notes = max(1, p.stack_count)
        gap = max(p.roll_tightness * r0, p.thickness * 1.25, L * 0.0015)
        if notes > 1:
            gap = max(gap, _stack_gap(p, L) * notes * 1.15)
        rmin = 0.3 * r0
        span = L * p.roll_amount
        span_end = min(span * (1.0 + p.roll_balance), L)
        span_start = min(span * (1.0 - p.roll_balance), L)
        if p.roll_from != "BOTH":
            span_end = span_start = min(span, L)
        sign = -1.0 if p.roll_flip else 1.0
        if p.roll_from in ("END", "BOTH"):
            th += sign * _roll_angle(s - (L - span_end), _fit_radius(r0, gap, rmin, span_end), gap, rmin)
        if p.roll_from in ("START", "BOTH"):
            th -= sign * _roll_angle(span_start - s, _fit_radius(r0, gap, rmin, span_start), gap, rmin)

    return th


def _tear(s, L, W, p, side):
    """How far a torn side edge is eaten in at arc length s."""
    if p.tear_depth <= 0.0:
        return 0.0
    x = s / L * p.tear_detail
    o = side * 13.7 + p.seed * 3.1
    n = noise.noise(Vector((x, o, 0.3)))
    hi = noise.noise(Vector((x * 5.3, o + 7.1, 1.1)))
    notch = max(0.0, noise.noise(Vector((x * 2.2, o + 2.9, 4.7))) - 0.25) * 3.0
    d = 0.15 + max(0.0, 0.5 + n) + 0.3 * hi + notch
    return max(0.0, d) * p.tear_depth * W


def _stack_gap(p, L):
    """Space between notes in a stack (auto = a little more than the paper)."""
    if p.stack_gap > 0:
        return p.stack_gap
    return max(p.thickness * 1.6, L * 0.002)


def _hull2d(pts):
    pts = sorted(set(pts))
    if len(pts) < 3:
        return pts
    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lo, hi = [], []
    for q in pts:
        while len(lo) >= 2 and cross(lo[-2], lo[-1], q) <= 0:
            lo.pop()
        lo.append(q)
    for q in reversed(pts):
        while len(hi) >= 2 and cross(hi[-2], hi[-1], q) <= 0:
            hi.pop()
        hi.append(q)
    return lo[:-1] + hi[:-1]


def _round_loop(hull, r, seg=6):
    """Hull grown outward by r with rounded corners (counter-clockwise)."""
    n = len(hull)
    if n < 3:
        return hull
    out = []
    for i in range(n):
        a, b, c = hull[i - 1], hull[i], hull[(i + 1) % n]
        e1 = (b[0] - a[0], b[1] - a[1])
        e2 = (c[0] - b[0], c[1] - b[1])
        a1 = math.atan2(e1[1], e1[0]) - math.pi / 2
        a2 = math.atan2(e2[1], e2[0]) - math.pi / 2
        while a2 < a1:
            a2 += 2 * math.pi
        steps = max(1, int(seg * (a2 - a1) / (math.pi / 2)))
        for t in range(steps + 1):
            ang = a1 + (a2 - a1) * t / steps
            out.append((b[0] + r * math.cos(ang), b[1] + r * math.sin(ang)))
    return out


def _band_material():
    mat = bpy.data.materials.get("Origa Rubber Band")
    if mat is None:
        mat = bpy.data.materials.new("Origa Rubber Band")
        mat.use_nodes = True
        b = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if b:
            b.inputs["Base Color"].default_value = (0.55, 0.38, 0.18, 1)
            b.inputs["Roughness"].default_value = 0.45
        mat.diffuse_color = (0.55, 0.38, 0.18, 1)
    return mat


def smooth01(t):
    t = min(max(t, 0.0), 1.0)
    return t * t * (3 - 2 * t)


def _densify(loop, n=128):
    """Add points along long straight runs so twists and wobble stay smooth.
    Corner points are kept exactly, so the band never cuts into the stack."""
    m = len(loop)
    per = sum(math.dist(loop[i], loop[(i + 1) % m]) for i in range(m)) or 1.0
    step = per / n
    out = []
    for i in range(m):
        a, c = loop[i], loop[(i + 1) % m]
        k = max(1, int(math.dist(a, c) / step))
        for t in range(k):
            out.append((a[0] + (c[0] - a[0]) * t / k, a[1] + (c[1] - a[1]) * t / k))
    return out


def _band_profile(shape, bw, bt):
    """Cross-section of the band as (lateral, outward) points, counter-clockwise."""
    if shape == "FLAT":
        return [(-bw / 2, -bt / 2), (bw / 2, -bt / 2), (bw / 2, bt / 2), (-bw / 2, bt / 2)]
    seg = 12
    return [(bw / 2 * math.cos(math.pi + 2 * math.pi * k / seg),
             bt / 2 * math.sin(math.pi + 2 * math.pi * k / seg)) for k in range(seg)]


def _band_tube(verts, faces, loop, lat0, to3d, bw, bt, p, seed, passes=1):
    """Sweep the band cross-section around a 2D loop (counter-clockwise).
    to3d(u, v, lat) maps loop-plane coordinates and the lateral axis to 3D.
    With passes > 1 it is one continuous band wound round several times: the
    turns lie side by side and step over at one spot, where the last turn
    crosses back over the others, like a real doubled-up rubber band."""
    base = _densify(loop, 720 if (p.band_twist or passes > 1) else 160)
    mb = len(base)
    if mb < 3:
        return
    r = random.Random(seed)
    o = (r.randrange(mb) + int(p.band_cross_pos * mb)) % mb   # where the crossing lands
    base = base[o:] + base[:o]
    cum = [0.0]
    for i in range(mb):
        cum.append(cum[-1] + math.dist(base[i], base[(i + 1) % mb]))
    per = cum[-1] or 1.0
    m = mb * passes

    # twists: each flips the band over (a half turn) along a short stretch
    ntw = max(0, p.band_twist)
    tw_h = 0.07 / passes
    # keep every twist clear of the join so the angle only ever climbs
    centers = [min(max((k + r.uniform(0.15, 0.85)) / ntw, tw_h * 1.5), 1.0 - tw_h * 1.5)
               for k in range(ntw)] if ntw else []
    # turns side by side, stepping over inside a window around t = 0.5
    gap = max(bw, bt) * (1.0 + 0.9 * p.band_turn_gap)
    slots = [(k - (passes - 1) / 2) * gap for k in range(passes)]
    cw = min(0.06 + 0.42 * p.band_cross_len, 0.48)
    # wobble: a shared part moves all turns together; a small per-turn part
    # only uses the free space between turns. Whole cycles only, so no jumps.
    size = max(bw, bt)
    wa = p.band_wobble * size * (0.9 if passes == 1 else 0.45)
    wi = p.band_wobble * min(size, max(0.0, gap - size) * 0.45) if passes > 1 else 0.0
    ph = [r.uniform(0, 6.283) for _ in range(4)]

    prof = _band_profile(p.band_shape, bw, bt)
    np_ = len(prof)
    flat = p.band_shape == "FLAT"
    rings = [[] for _ in range(np_ * (2 if flat else 1))]
    for i in range(m):
        k, ib = divmod(i, mb)
        t = cum[ib] / per
        tg = (k + t) / passes
        a, c = base[ib - 1], base[(ib + 1) % mb]
        tu, tv = c[0] - a[0], c[1] - a[1]
        ln = math.hypot(tu, tv) or 1.0
        nu, nv = tv / ln, -tu / ln              # outward for counter-clockwise loop
        phi = 0.0
        for c0 in centers:
            phi += math.pi * smooth01((tg - c0 + tw_h) / (2 * tw_h))
        cs, sn = math.cos(phi), math.sin(phi)
        # lift the twisted section so its lowest edge still rests on the paper
        lift = (bw / 2) * abs(sn) + (bt / 2) * abs(cs) - bt / 2
        lat = lat0 + slots[k]
        if passes > 1:
            u = smooth01((t - (0.5 - cw)) / (2 * cw))
            lat += (slots[(k + 1) % passes] - slots[k]) * u
            if k == passes - 1 and 0.0 < u < 1.0:
                me_ = slots[k] + (slots[0] - slots[k]) * u
                dmin = min(abs(me_ - (slots[j] + (slots[j + 1] - slots[j]) * u))
                           for j in range(passes - 1))
                ov = smooth01((size * 1.6 - dmin) / (size * 0.8)) * smooth01(min(u, 1.0 - u) / 0.06)
                lift += bt * 1.12 * ov            # ride over the other turns
        lat += wa * (0.5 * math.sin(2 * math.pi * t + ph[0])
                     + 0.3 * math.sin(4 * math.pi * t + ph[1])
                     + 0.2 * math.sin(10 * math.pi * t + ph[2]))
        lat += wi * math.sin(2 * math.pi * tg + ph[3])
        pts = []
        for (pl, pn) in prof:
            l2 = pl * cs - pn * sn
            n2 = pl * sn + pn * cs + lift
            pts.append(to3d(base[ib][0] + nu * n2, base[ib][1] + nv * n2, lat + l2))
        if flat:
            # each side gets its own vertices so the four corners stay crisp
            for q in range(np_):
                for e, pt in enumerate((pts[q], pts[(q + 1) % np_])):
                    rings[2 * q + e].append(len(verts))
                    verts.append(pt)
        else:
            for q in range(np_):
                rings[q].append(len(verts))
                verts.append(pts[q])
    # an odd number of half turns joins each side to the opposite one
    sh = (np_ // 2) if ntw % 2 else 0
    for q in range(np_):
        if flat:
            a0, a1 = rings[2 * q], rings[2 * q + 1]
            b0, b1 = rings[2 * ((q + sh) % np_)], rings[2 * ((q + sh) % np_) + 1]
        else:
            a0, a1 = rings[q], rings[(q + 1) % np_]
            b0, b1 = rings[(q + sh) % np_], rings[(q + 1 + sh) % np_]
        for i in range(m):
            if i < m - 1:
                faces.append((a0[i], a0[i + 1], a1[i + 1], a1[i]))
            else:
                faces.append((a0[i], b0[0], b1[0], a1[i]))


def _band_loop_across(layers_xyz, ny, rows, frac, margin):
    """Outline of the stack sliced at one point along its length: ((y, z) loop, x)."""
    xs = [v[0] for lay in layers_xyz for v in lay]
    x0, x1 = min(xs), max(xs)
    xb = x0 + (x1 - x0) * frac
    pts = []
    for lay in layers_xyz:
        for j in range(ny + 1):
            for i in range(rows - 1):
                a = lay[i * (ny + 1) + j]
                c = lay[(i + 1) * (ny + 1) + j]
                if (a[0] - xb) * (c[0] - xb) <= 0 and abs(c[0] - a[0]) > 1e-9:
                    t = (xb - a[0]) / (c[0] - a[0])
                    y_, z_ = a[1] + (c[1] - a[1]) * t, a[2] + (c[2] - a[2]) * t
                    # a hair of thickness, so a single flat sheet still has an outline
                    pts.append((round(y_, 6), round(z_ + 1e-5, 6)))
                    pts.append((round(y_, 6), round(z_ - 1e-5, 6)))
    return _round_loop(_hull2d(pts), margin), xb


def _band_loop_along(layers_xyz, ny, rows, frac, margin):
    """Outline of the stack sliced across its width: ((x, z) loop, y)."""
    fj = frac * ny
    j0 = min(int(fj), ny - 1) if ny > 0 else 0
    j1 = min(j0 + 1, ny)
    t = fj - j0
    pts, ys = [], []
    for lay in layers_xyz:
        for i in range(rows):
            a = lay[i * (ny + 1) + j0]
            c = lay[i * (ny + 1) + j1]
            x_, z_ = a[0] + (c[0] - a[0]) * t, a[2] + (c[2] - a[2]) * t
            pts.append((round(x_, 6), round(z_ + 1e-5, 6)))
            pts.append((round(x_, 6), round(z_ - 1e-5, 6)))
            ys.append(a[1] + (c[1] - a[1]) * t)
    return _round_loop(_hull2d(pts), margin), sum(ys) / len(ys)


def _strap_material():
    mat = bpy.data.materials.get("Origa Paper Strap")
    if mat is None:
        mat = bpy.data.materials.new("Origa Paper Strap")
        mat.use_nodes = True
        b = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if b:
            b.inputs["Base Color"].default_value = (0.78, 0.66, 0.42, 1)
            b.inputs["Roughness"].default_value = 0.7
        mat.diffuse_color = (0.78, 0.66, 0.42, 1)
    return mat


def _sync_band(obj, layers_xyz, ny, rows, L, W, swap):
    """Rubber band(s) or a paper strap around the stack: a child object."""
    p = obj.origa
    bo = bpy.data.objects.get(p.band_name) if p.band_name else None
    if not p.band:
        if bo is not None:
            me = bo.data
            bpy.data.objects.remove(bo)
            if me.users == 0:
                bpy.data.meshes.remove(me)
        p["band_name"] = ""
        return
    if bo is None or bo.parent is not obj:
        me = bpy.data.meshes.new(f"{obj.name} Band")
        bo = bpy.data.objects.new(f"{obj.name} Band", me)
        for col in obj.users_collection:
            col.objects.link(bo)
        bo.parent = obj
        bo.matrix_parent_inverse.identity()
        p["band_name"] = bo.name
    mat = _strap_material() if p.band_style == "STRAP" else _band_material()
    if bo.data.materials:
        if bo.data.materials[0] is None or bo.data.materials[0].name in ("Origa Rubber Band", "Origa Paper Strap"):
            bo.data.materials[0] = mat
    else:
        bo.data.materials.append(mat)

    bt = max(p.band_thickness, 1e-4)
    margin = max(p.thickness, 0.0) * 0.5 + bt * 0.5
    verts, faces = [], []
    n = max(1, p.band_count)
    wraps = max(1, p.band_wraps)
    across = p.band_direction == "WIDTH"
    if p.band_style == "STRAP":
        # a paper strap follows the paper: round a roll or fold, across a flat stack
        curled = p.roll_amount > 0.05 or (p.fold_count > 0 and p.fold_angle > 30)
        across = not curled
    bw = p.band_width * (L if across else W)
    if across:
        def to3d(u, v, lat):
            return (u, -lat, v) if swap else (lat, u, v)
    else:
        def to3d(u, v, lat):
            return (lat, -u, v) if swap else (u, lat, v)
    get = _band_loop_across if across else _band_loop_along
    for b in range(n):
        if n == 1:
            frac = p.band_position
        else:
            frac = p.band_position + (b - (n - 1) / 2) * p.band_spacing
        frac = min(max(frac, 0.02), 0.98)
        loop, lat0 = get(layers_xyz, ny, rows, frac, margin)
        if len(loop) < 3:
            continue
        _band_tube(verts, faces, loop, lat0, to3d, bw, bt, p,
                   seed=p.seed * 7919 + b * 131 + 3, passes=wraps)
    me = bo.data
    me.clear_geometry()
    me.from_pydata(verts, [], faces)
    me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
    me.update()


def _integrate(thetas, ds):
    cx, cz = [0.0], [0.0]
    for k in range(len(thetas) - 1):
        ta, tb = thetas[k], thetas[k + 1]
        cx.append(cx[-1] + 0.5 * (math.cos(ta) + math.cos(tb)) * ds)
        cz.append(cz[-1] + 0.5 * (math.sin(ta) + math.sin(tb)) * ds)
    return cx, cz


# Detail levels: max bend per edge loop (degrees), longest flat span (share of
# length), loops across a cupped/skewed width, crumple grid (along, across).
DETAIL = {
    "LOW":    dict(angle=15.0, span=1 / 3, across=4, crumple=(40, 10), anim=24),
    "MEDIUM": dict(angle=8.0, span=1 / 6, across=8, crumple=(80, 20), anim=48),
    "HIGH":   dict(angle=4.0, span=1 / 12, across=12, crumple=(160, 40), anim=96),
}


def _is_animated(obj):
    p = obj.origa
    return bool(p.flutter) or _has_origa_keys(obj)


def _pick_rows(thetas, ds, L, max_angle, max_len, twist_rate):
    """Edge loops only where the paper turns: accumulate bend (plus twist)
    and drop a loop each time it passes max_angle, or after max_len."""
    last = len(thetas) - 1
    ks, acc_a, acc_l = [0], 0.0, 0.0
    for k in range(1, last + 1):
        acc_a += abs(thetas[k] - thetas[k - 1]) + twist_rate * ds
        acc_l += ds
        if acc_a >= max_angle or acc_l >= max_len - 1e-9:
            ks.append(k)
            acc_a = acc_l = 0.0
    if ks[-1] != last:
        if last - ks[-1] < 3 and len(ks) > 1:
            ks[-1] = last
        else:
            ks.append(last)
    return ks


def build_sheet(obj, frame=None):
    p = obj.origa
    if not p.is_paper or obj.type != "MESH" or p.is_member:
        return

    long_l, short_w = p.length, p.width
    if p.bend_axis == "LENGTH":
        L, W = long_l, short_w
    else:
        L, W = short_w, long_l

    uniform = p.detail == "UNIFORM"
    lvl = DETAIL.get(p.detail, DETAIL["MEDIUM"])
    animated = _is_animated(obj)

    if uniform:
        nx = max(4, p.res_bend)
        ny = max(1, p.res_cross)
    else:
        # across the width: a straight line unless something bends it that way
        ny = 1
        if abs(p.cross_bend) > 1e-3:
            ny = max(ny, math.ceil(abs(p.cross_bend) / lvl["angle"]))
        if p.roll_amount > 0 and (abs(p.roll_skew) > 1e-4 or abs(p.roll_flare) > 1e-4):
            ny = max(ny, lvl["across"])
        if p.crumple:
            ny = max(ny, lvl["crumple"][1])
        ny = max(ny, p.cross_loops)
        anim_rows = max(lvl["anim"], lvl["crumple"][0] if p.crumple else 0)
        nx = anim_rows if animated else 300   # 300 = dense sampling, thinned below

    phase = math.radians(p.wave_phase)
    if p.flutter and frame is not None:
        phase += frame * p.flutter_speed * 0.1

    # ---- integrate the centre-line in the XZ plane (arc-length exact) ----
    sub = 8
    m = nx * sub
    ds = L / m
    thetas = [_theta(k * ds, L, p, phase) for k in range(m + 1)]
    cx, cz = _integrate(thetas, ds)

    if uniform or animated:
        # fixed loop count: steady topology for animation and uniform mode
        ks = [i * sub for i in range(nx + 1)]
    else:
        max_len = L * lvl["span"]
        if p.crumple:
            max_len = min(max_len, L / lvl["crumple"][0])
        if p.tear_depth > 0:
            max_len = min(max_len, L / max(p.tear_detail * 5.0, 4.0))
        if p.wave_amount:
            max_len = min(max_len, L / max(p.wave_count * 8.0, 4.0))
        twist_rate = abs(math.radians(p.twist)) / L
        ks = _pick_rows(thetas, ds, L, math.radians(lvl["angle"]), max_len, twist_rate)

    # ---- anchor: keep one point fixed & flat so the sheet doesn't swing ----
    ak = {"START": 0, "CENTER": m // 2, "END": m, "GROUND": 0}[p.anchor]
    a0 = 0.0 if p.anchor == "GROUND" else thetas[ak]
    ca, sa = math.cos(-a0), math.sin(-a0)
    ox, oz = cx[ak], cz[ak]

    # ---- uneven roll: each row rolls a different amount (cone-shaped rolls) ----
    row_delta = None
    if p.roll_amount > 0.0 and (abs(p.roll_skew) > 1e-4 or abs(p.roll_flare) > 1e-4):
        row_delta = []
        for j in range(ny + 1):
            t = 2.0 * j / ny - 1.0
            f = 1.0 + p.roll_skew * t + p.roll_flare * (t * t - 0.33)
            th_j = [_theta(k * ds, L, p, phase, max(f, 0.1)) for k in range(m + 1)]
            jx, jz = _integrate(th_j, ds)
            jox, joz = jx[ak], jz[ak]
            row_delta.append([((jx[k] - jox) - (cx[k] - ox),
                               (jz[k] - joz) - (cz[k] - oz)) for k in ks])

    twist = math.radians(p.twist)
    cross = math.radians(p.cross_bend)
    kc = cross / W if abs(cross) > 1e-6 else 0.0
    seed_v = Vector((p.seed * 17.31, p.seed * 5.77, p.seed * 3.13))

    verts, uvs_per_vert, norms, edge_vals = [], [], [], []
    edge_w = 0.1 * min(L, W)
    for i, k in enumerate(ks):
        s = k * ds
        # centre point & frame (rotated to anchor)
        x0, z0 = cx[k] - ox, cz[k] - oz
        px, pz = x0 * ca - z0 * sa, x0 * sa + z0 * ca
        th = thetas[k] - a0
        T = Vector((math.cos(th), 0.0, math.sin(th)))
        B = Vector((0.0, 1.0, 0.0))
        N = Vector((-math.sin(th), 0.0, math.cos(th)))
        tau = twist * (s / L - 0.5)
        if p.flutter and frame is not None and p.twist_flutter:
            tau += math.radians(p.twist_flutter) * math.sin(
                2.0 * math.pi * s / L + phase * 1.37)
        Bt = B * math.cos(tau) + N * math.sin(tau)
        Nt = N * math.cos(tau) - B * math.sin(tau)
        C = Vector((px, 0.0, pz))

        v_lo = -W / 2.0 + _tear(s, L, W, p, 0)
        v_hi = W / 2.0 - _tear(s, L, W, p, 1)
        if v_hi - v_lo < W * 0.05:
            mid = 0.5 * (v_hi + v_lo)
            v_lo, v_hi = mid - W * 0.025, mid + W * 0.025
        for j in range(ny + 1):
            v = v_lo + (v_hi - v_lo) * j / ny
            if kc:
                off_b = math.sin(kc * v) / kc
                off_n = (1.0 - math.cos(kc * v)) / kc
            else:
                off_b, off_n = v, 0.0
            P = C + Bt * off_b + Nt * off_n
            if row_delta is not None:
                dx, dz = row_delta[j][i]
                P += Vector((dx * ca - dz * sa, 0.0, dx * sa + dz * ca))

            if p.crumple:
                q = Vector((s, v, 0.0)) * (p.crumple_scale / max(W, 1e-4)) + seed_v
                n1 = noise.noise(q)
                n2 = noise.noise(q * 2.7 + Vector((3.1, 1.7, 0.4)))
                d = n1 + 0.45 * n2
                if p.crumple_sharp:
                    d = (1.0 - p.crumple_sharp) * d + p.crumple_sharp * (0.6 - abs(d) * 1.6)
                P += Nt * d * p.crumple * W * 0.08

            verts.append((P.x, P.y, P.z))
            norms.append((Nt.x, Nt.y, Nt.z))
            e = min(s, L - s, v - v_lo, v_hi - v) / edge_w
            edge_vals.append(1.0 - min(max(e, 0.0), 1.0))
            if p.bend_axis == "LENGTH":
                uvs_per_vert.append((s / L, (v + W / 2.0) / W))
            else:
                uvs_per_vert.append(((v + W / 2.0) / W, 1.0 - s / L))

    # ---- stack: extra notes nested outside the first, so folds stay folded ----
    swap = p.bend_axis != "LENGTH"
    notes = max(1, p.stack_count)
    pos_turn = sum(max(thetas[q + 1] - thetas[q], 0.0) for q in range(m))
    neg_turn = sum(max(thetas[q] - thetas[q + 1], 0.0) for q in range(m))
    outward = -1.0 if pos_turn >= neg_turn else 1.0
    if p.stack_flip:
        outward = -outward
    gapd = _stack_gap(p, L)
    rng = random.Random(p.seed * 7919 + 11)
    layers = []
    fan = math.radians(p.stack_fan)
    if fan and notes > 1:
        r0 = verts[:ny + 1]
        fpx = sum(q[0] for q in r0) / len(r0)
        fpy = sum(q[1] for q in r0) / len(r0)
    for n_i in range(notes):
        off = outward * gapd * n_i
        slide = (rng.uniform(-1, 1) * p.stack_jitter * W * 0.04) if n_i else 0.0
        lay = []
        if fan and notes > 1:
            # spread like a hand of cards, pivoting at the start of the sheet
            ang = fan * (n_i / (notes - 1) - 0.5) + rng.uniform(-1, 1) * p.stack_jitter * 0.05
            ca_, sa_ = math.cos(ang), math.sin(ang)
            for (x, y, z), (nx_, ny_, nz_) in zip(verts, norms):
                x1, y1 = x - fpx, y - fpy
                lay.append((fpx + x1 * ca_ - y1 * sa_ + nx_ * off,
                            fpy + x1 * sa_ + y1 * ca_ + ny_ * off + slide, z + nz_ * off))
        else:
            for (x, y, z), (nx_, ny_, nz_) in zip(verts, norms):
                lay.append((x + nx_ * off, y + ny_ * off + slide, z + nz_ * off))
        layers.append(lay)

    rows = len(ks)
    r = ny + 1
    per = rows * r
    all_verts, faces = [], []
    for n_i, lay in enumerate(layers):
        base = n_i * per
        for (x, y, z) in lay:
            all_verts.append((y, -x, z) if swap else (x, y, z))
        for i in range(rows - 1):
            for j in range(ny):
                a = base + i * r + j
                faces.append((a, a + r, a + r + 1, a + 1))
    _sync_band(obj, layers, ny, rows, L, W, swap)
    uvs_per_vert = uvs_per_vert * notes
    verts = all_verts

    me = obj.data
    me.clear_geometry()
    me.from_pydata(verts, [], faces)
    uv = me.uv_layers.new(name="UVMap") if not me.uv_layers else me.uv_layers[0]
    loop_uvs = []
    for poly in me.polygons:
        for li in poly.loop_indices:
            loop_uvs.extend(uvs_per_vert[me.loops[li].vertex_index])
    if p.uv_flip or p.uv_mirror:
        for q in range(0, len(loop_uvs), 2):
            if p.uv_flip:
                loop_uvs[q] = 1.0 - loop_uvs[q]
                loop_uvs[q + 1] = 1.0 - loop_uvs[q + 1]
            if p.uv_mirror:
                loop_uvs[q + 1] = 1.0 - loop_uvs[q + 1]
    uv.data.foreach_set("uv", loop_uvs)
    # 0 in the middle of the paper, 1 at its edges: drives Aged / Burnt / Wet
    att = me.attributes.get("origa_edge") or me.attributes.new("origa_edge", "FLOAT", "POINT")
    att.data.foreach_set("value", edge_vals * notes)
    me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
    me.update()

    p["bend_len"] = L
    _sync_thickness(obj)
    _sync_smooth(obj)


def _sync_smooth(obj):
    p = obj.origa
    mod = obj.modifiers.get("Origa Smooth")
    if p.smooth_levels > 0:
        if mod is None:
            mod = obj.modifiers.new("Origa Smooth", "SUBSURF")
            # smooth first, then give it thickness
            idx = list(obj.modifiers).index(mod)
            if idx > 0:
                try:
                    obj.modifiers.move(idx, 0)
                except Exception:
                    try:
                        with bpy.context.temp_override(object=obj):
                            bpy.ops.object.modifier_move_to_index(modifier=mod.name, index=0)
                    except Exception:
                        pass
        mod.levels = p.smooth_levels
        mod.render_levels = p.smooth_levels
    elif mod is not None:
        obj.modifiers.remove(mod)


def _sync_thickness(obj):
    p = obj.origa
    mod = obj.modifiers.get("Origa Thickness")
    if p.thickness > 0.0:
        if mod is None:
            mod = obj.modifiers.new("Origa Thickness", "SOLIDIFY")
            mod.offset = 0.0
            mod.use_even_offset = False   # even offset spikes on tight rolls
            mod.use_quality_normals = True
        mod.thickness = p.thickness
        mod.use_even_offset = False
    elif mod is not None:
        obj.modifiers.remove(mod)


def _upd(self, context):
    if _SUSPEND:
        return
    obj = self.id_data
    if self.is_member:
        _group_propagate(obj)
        return
    if self.flutter and context:
        _lock_for_render(context.scene)
    if self.size_preset != "CUSTOM":
        _apply_size(self)
    build_sheet(obj, context.scene.frame_current if context else None)


def _bend_len(p):
    return p.length if p.bend_axis == "LENGTH" else p.width


def _keep_shape(p):
    """Resizing the sheet scales the roll with it, so a roll stays rolled
    (same number of turns) instead of unrolling as the paper gets shorter."""
    old, new = p.bend_len, _bend_len(p)
    if p.keep_shape and old > 0 and abs(new - old) > 1e-9:
        p["roll_radius"] = max(p.roll_radius * new / old, 0.0005)


def _upd_size(self, context):
    if _SUSPEND:
        return
    _apply_size(self)
    _keep_shape(self)
    _upd(self, context)


def _upd_length(self, context):
    if _SUSPEND:
        return
    _apply_size(self)
    _keep_shape(self)
    _upd(self, context)


def _upd_width(self, context):
    global _SUSPEND
    if _SUSPEND:
        return
    if self.size_preset != "CUSTOM":
        # typing a width means the sheet is no longer a standard size
        _SUSPEND = True
        self.size_preset = "CUSTOM"
        _SUSPEND = False
    _keep_shape(self)
    _upd(self, context)


# --------------------------------------------------------------------------
# Properties
# --------------------------------------------------------------------------
BAND_STYLES = {
    "SINGLE":  dict(band_shape="ROUND", band_wraps=1, band_twist=0, band_cross_len=0.0, band_wobble=0.0,
                    band_width=0.022, band_turn_gap=0.5),
    "WOUND":   dict(band_shape="ROUND", band_wraps=3, band_twist=0, band_cross_len=0.0, band_wobble=0.2,
                    band_width=0.02, band_turn_gap=0.5),
    "CROSSED": dict(band_shape="FLAT", band_wraps=2, band_twist=0, band_cross_len=0.8, band_wobble=0.0,
                    band_width=0.018, band_turn_gap=6.0),
    "CORD":    dict(band_shape="ROUND", band_wraps=3, band_twist=0, band_cross_len=0.0, band_wobble=0.6,
                    band_width=0.012, band_turn_gap=0.0),
    "STRAP":   dict(band_shape="FLAT", band_wraps=1, band_twist=0, band_cross_len=0.0, band_wobble=0.0,
                    band_width=0.34, band_turn_gap=0.5, band_count=1),
}


def _set_many(p, values):
    global _SUSPEND
    old = _SUSPEND
    _SUSPEND = True
    try:
        for k, v in values.items():
            setattr(p, k, v)
    finally:
        _SUSPEND = old


def _upd_band_style(self, context):
    vals = BAND_STYLES.get(self.band_style)
    if vals:
        vals = dict(vals)
        if self.band_style == "STRAP":
            vals["band_thickness"] = max(self.thickness * 0.6, 0.002)
        # a preset sets the style without switching the band on; a person picking one does
        _set_many(self, vals if _SUSPEND else {"band": True, **vals})
    _upd(self, context)


def _upd_wear(self, context):
    w = self.wear
    _set_many(self, dict(crumple=w * 0.45, crumple_scale=5.0, crumple_sharp=0.8,
                         edge_curl=w * 18.0, edge_curl_size=0.2))
    _upd(self, context)


EDGE_TEAR = {"CLEAN": 0.0, "AGED": 0.012, "BURNT": 0.06, "WET": 0.0}


def _upd_edges(self, context):
    vals = {"tear_depth": EDGE_TEAR[self.edges]}
    if self.edges == "BURNT":
        vals["tear_detail"] = 10.0
    _set_many(self, vals)
    _upd(self, context)
    _apply_edge_material(self.id_data)


class OrigaProps(bpy.types.PropertyGroup):
    is_paper: BoolProperty(default=False)

    # sheet
    size_preset: EnumProperty(
        name="Size",
        items=[(k, v[0], "") for k, v in SIZES.items()] + [("CUSTOM", "Custom", "")],
        default="USD", update=_upd_size)
    length: FloatProperty(name="Length", default=2.0, min=0.01, soft_max=20, unit="LENGTH", update=_upd_length)
    width: FloatProperty(name="Width", default=0.846, min=0.01, soft_max=20, unit="LENGTH", update=_upd_width)
    keep_shape: BoolProperty(
        name="Keep Shape When Resizing", default=True,
        description="Rolls scale with the sheet, so changing Length or Width keeps the same shape instead of unrolling")
    bend_len: FloatProperty(default=0.0, options={"HIDDEN"})
    thickness: FloatProperty(name="Thickness", default=0.006, min=0.0, soft_max=0.1,
                             precision=4, unit="LENGTH", update=_upd)
    uv_flip: BoolProperty(name="Flip Texture", default=False, update=_upd,
                          description="Run the image the other way along the sheet")
    uv_mirror: BoolProperty(name="Mirror Texture", default=False, update=_upd)
    detail: EnumProperty(
        name="Detail",
        items=[("LOW", "Low Poly", "Fewest faces: edge loops only where the paper bends"),
               ("MEDIUM", "Medium", "Smoother curves, still light"),
               ("HIGH", "High", "Very smooth curves"),
               ("UNIFORM", "Uniform Grid", "Even grid using the resolution values below")],
        default="LOW", update=_upd)
    smooth_levels: IntProperty(
        name="Smooth", default=0, min=0, max=3, update=_upd,
        description="Adds a Subdivision Surface modifier: low-poly mesh to edit, smooth result")
    cross_loops: IntProperty(
        name="Cross Loops", default=1, min=1, max=200, update=_upd,
        description="Minimum number of segments across the sheet, so there are vertices to grab along the whole length of a roll or fold")
    res_bend: IntProperty(name="Resolution", default=120, min=4, max=1000, update=_upd)
    res_cross: IntProperty(name="Cross Resolution", default=24, min=1, max=400, update=_upd)
    bend_axis: EnumProperty(name="Bend Across",
                            items=[("LENGTH", "Length", "Folds/waves run along the long side"),
                                   ("WIDTH", "Width", "Folds/waves run along the short side")],
                            default="LENGTH", update=_upd)
    anchor: EnumProperty(name="Anchor",
                         items=[("START", "Start", ""), ("CENTER", "Center", ""), ("END", "End", ""),
                                ("GROUND", "Ground", "Start sits at the origin, nothing is re-levelled "
                                 "(use for standing receipts and arches)")],
                         default="CENTER", update=_upd)

    # wave
    wave_amount: FloatProperty(name="Wave", default=0.0, soft_min=-90, soft_max=90,
                               description="Peak tilt of the wave in degrees", update=_upd)
    wave_count: FloatProperty(name="Waves", default=1.0, min=0.0, soft_max=6.0, update=_upd)
    wave_phase: FloatProperty(name="Phase", default=0.0, update=_upd)

    # twist / cross bend
    twist: FloatProperty(name="Twist", default=0.0, soft_min=-360, soft_max=360, update=_upd)
    cross_bend: FloatProperty(name="Cup", default=0.0, soft_min=-180, soft_max=180,
                              description="Bend across the other axis (like a held bill)", update=_upd)

    # folds
    fold_count: IntProperty(name="Folds", default=0, min=0, max=12, update=_upd)
    fold_angle: FloatProperty(name="Fold Angle", default=150.0, min=0.0, max=180.0, update=_upd)
    fold_style: EnumProperty(name="Style",
                             items=[("ACCORDION", "Accordion (Z)", "Alternate mountain/valley"),
                                    ("SAME", "Same Way", "Every fold turns the same direction")],
                             default="ACCORDION", update=_upd)
    fold_flip: BoolProperty(name="Flip", default=False, update=_upd)
    fold_offset: FloatProperty(name="Offset", default=0.0, min=-0.9, max=0.9, update=_upd)
    crease_softness: FloatProperty(name="Softness", default=0.08, min=0.005, max=1.0, update=_upd)

    # roll
    roll_amount: FloatProperty(name="Roll", default=0.0, min=0.0, max=1.0, subtype="FACTOR", update=_upd)
    roll_radius: FloatProperty(name="Radius", default=0.18, min=0.005, soft_max=2.0, unit="LENGTH", update=_upd)
    roll_tightness: FloatProperty(name="Layer Gap", subtype="FACTOR", default=0.18, min=0.0, max=1.0, update=_upd,
                                  description="How much the roll tightens each turn")
    roll_from: EnumProperty(name="From",
                            items=[("END", "End", ""), ("START", "Start", ""), ("BOTH", "Both (Scroll)", "")],
                            default="END", update=_upd)
    roll_flip: BoolProperty(name="Roll Down", default=False, update=_upd)
    roll_balance: FloatProperty(name="Balance", default=0.0, min=-1.0, max=1.0, update=_upd,
                                description="Scroll: roll more at one end than the other")
    roll_skew: FloatProperty(name="Unevenness", default=0.0, min=-0.9, max=0.9, update=_upd,
                             description="Make rolls fatter on one side than the other, like a hand-rolled scroll")

    roll_flare: FloatProperty(name="Flare", default=0.0, min=-0.9, max=1.5, update=_upd,
                              description="Rolls swell at their ends (+) or bulge in the middle (-)")

    # stack of notes + rubber band
    stack_count: IntProperty(name="Notes", default=1, min=1, max=60, update=_upd,
                             description="How many notes are stacked together, each nested outside the last")
    stack_gap: FloatProperty(name="Spacing", default=0.0, min=0.0, soft_max=0.05, precision=4,
                             unit="LENGTH", update=_upd,
                             description="Space between notes (0 = automatic, just over the paper thickness)")
    stack_jitter: FloatProperty(name="Messy", default=0.3, min=0.0, max=1.0, subtype="FACTOR",
                                update=_upd, description="Slightly offset each note so the stack looks hand-made")
    stack_flip: BoolProperty(name="Stack Inward", default=False, update=_upd,
                             description="Grow the stack on the other side of the paper")
    band: BoolProperty(name="Rubber Band", default=False, update=_upd)
    band_count: IntProperty(name="Bands", default=1, min=1, max=4, update=_upd)
    band_direction: EnumProperty(
        name="Direction",
        items=[("LENGTH", "Lengthwise", "Runs the long way, around the fold or roll"),
               ("WIDTH", "Widthwise", "Wraps the short way across the stack")],
        default="LENGTH", update=_upd)
    band_position: FloatProperty(name="Position", default=0.5, min=0.0, max=1.0, subtype="FACTOR", update=_upd)
    band_spacing: FloatProperty(name="Band Spacing", default=0.18, min=0.02, max=0.5, update=_upd)
    band_width: FloatProperty(name="Band Width", default=0.022, min=0.002, max=0.6, update=_upd)
    band_thickness: FloatProperty(name="Band Thickness", default=0.01, min=0.0005, soft_max=0.05,
                                  precision=4, unit="LENGTH", update=_upd)
    band_shape: EnumProperty(
        name="Band Shape",
        items=[("ROUND", "Round", "Soft, rounded rubber"),
               ("FLAT", "Flat", "Flat strip with four crisp edges, like most real rubber bands")],
        default="ROUND", update=_upd)
    band_twist: IntProperty(name="Twists", default=0, min=0, max=6, update=_upd,
                            description="Places where the band is twisted over on itself")
    band_wraps: IntProperty(name="Wraps", default=1, min=1, max=6, update=_upd,
                            description="How many times each band is wound round the stack")
    band_cross_len: FloatProperty(name="Cross Length", default=0.0, min=0.0, max=1.0, subtype="FACTOR",
                                  update=_upd,
                                  description="How long the turns take to cross: a short kink, or a long X across the stack")
    band_cross_pos: FloatProperty(name="Cross Position", default=0.0, min=0.0, max=1.0, subtype="FACTOR",
                                  update=_upd, description="Turn the crossing point round the stack")
    band_turn_gap: FloatProperty(name="Turn Spacing", default=0.5, min=0.0, max=8.0, update=_upd,
                                 description="Space between the turns of a wound band (0 = turns touch)")
    band_wobble: FloatProperty(name="Wobble", default=0.0, min=0.0, max=1.0, subtype="FACTOR", update=_upd,
                               description="Let the band drift sideways instead of running perfectly straight")
    band_style: EnumProperty(
        name="Band Style",
        items=[("SINGLE", "Single", "One rubber band, once round"),
               ("WOUND", "Wound", "One band wound round three times"),
               ("CROSSED", "Crossed", "Two turns crossing in a long X"),
               ("CORD", "Cord", "Thin band wound tight like a cord"),
               ("STRAP", "Paper Strap", "A bank-style paper strap"),
               ("CUSTOM", "Custom", "Your own band settings")],
        default="CUSTOM", update=_upd_band_style)
    stack_fan: FloatProperty(name="Fan", default=0.0, soft_min=-120, soft_max=120, update=_upd,
                             description="Spread the notes out like a hand of cards (degrees across the stack)")
    wear: FloatProperty(name="Wear", default=0.0, min=0.0, max=1.0, subtype="FACTOR", update=_upd_wear,
                        description="Crumple, creases and curled corners together, for used paper")
    edges: EnumProperty(
        name="Edges",
        items=[("CLEAN", "Clean", "Crisp, new paper"),
               ("AGED", "Aged", "Yellowed, slightly ragged edges"),
               ("BURNT", "Burnt", "Torn, darkened, burnt edges"),
               ("WET", "Wet", "Darker, shinier, soaked-looking paper")],
        default="CLEAN", update=_upd_edges)
    band_name: StringProperty(default="", options={"HIDDEN"})
    preset_key: StringProperty(default="FLAT", options={"HIDDEN"})
    group: StringProperty(default="", options={"HIDDEN"})
    is_member: BoolProperty(default=False, options={"HIDDEN"})
    pile_src: StringProperty(default="", options={"HIDDEN"})

    # torn edges
    tear_depth: FloatProperty(name="Torn Edges", default=0.0, min=0.0, max=0.3, update=_upd,
                              description="How deep the ragged side edges bite in")
    tear_detail: FloatProperty(name="Tear Detail", default=8.0, min=0.5, soft_max=40.0, update=_upd)

    # edges
    edge_curl: FloatProperty(name="Edge Curl", default=0.0, soft_min=-180, soft_max=180, update=_upd)
    edge_curl_size: FloatProperty(name="Curl Size", default=0.2, min=0.01, max=0.5, update=_upd)

    # independent end curls
    curl_start: FloatProperty(name="Start Curl", default=0.0, soft_min=-360, soft_max=360, update=_upd)
    curl_start_size: FloatProperty(name="Size", default=0.1, min=0.01, max=0.9, update=_upd)
    curl_end: FloatProperty(name="End Curl", default=0.0, soft_min=-360, soft_max=360, update=_upd)
    curl_end_size: FloatProperty(name="Size", default=0.15, min=0.01, max=0.9, update=_upd)

    # lift / stand up
    lift_angle: FloatProperty(name="Lift", default=0.0, soft_min=-180, soft_max=180,
                              description="Turn the sheet up (90 = stands upright)", update=_upd)
    lift_at: FloatProperty(name="At", default=0.3, min=0.0, max=1.0, subtype="FACTOR", update=_upd)
    lift_softness: FloatProperty(name="Bend Size", default=0.08, min=0.005, max=1.0, update=_upd)

    # arches
    arch_count: IntProperty(name="Arches", default=0, min=0, max=40, update=_upd)
    arch_height: FloatProperty(name="Height", default=0.1, min=0.0, max=1.0, update=_upd,
                               description="Height of the first arch, as a share of sheet length")
    arch_width: FloatProperty(name="Width", default=0.03, min=0.002, max=0.5, update=_upd,
                              description="How wide each rounded top is")
    arch_decay: FloatProperty(name="Shrink", default=0.85, min=0.1, max=2.0, update=_upd,
                              description="Each next arch is this times the previous (>1 grows)")
    arch_start: FloatProperty(name="Flat Lead-in", default=0.3, min=0.0, max=0.95, update=_upd)
    arch_lean: FloatProperty(name="Lean", default=0.0, soft_min=-45, soft_max=45, update=_upd)

    # crumple
    crumple: FloatProperty(name="Crumple", default=0.0, min=0.0, soft_max=2.0, update=_upd)
    crumple_scale: FloatProperty(name="Detail", default=3.0, min=0.1, soft_max=20.0, update=_upd)
    crumple_sharp: FloatProperty(name="Sharp Origas", default=0.5, min=0.0, max=1.0, update=_upd)
    seed: IntProperty(name="Seed", default=0, update=_upd)

    # animation
    flutter: BoolProperty(name="Animate Flutter", default=False, update=_upd,
                          description="Wave travels over time (flying money)")
    flutter_speed: FloatProperty(name="Speed", default=1.5, soft_min=-10, soft_max=10, update=_upd)
    twist_flutter: FloatProperty(name="Twist Wobble", default=15.0, soft_max=90, update=_upd)


# --------------------------------------------------------------------------
# Presets
# --------------------------------------------------------------------------
_RESET = dict(wave_amount=0.0, wave_count=1.0, wave_phase=0.0, twist=0.0, cross_bend=0.0,
              fold_count=0, fold_angle=150.0, fold_style="ACCORDION", fold_flip=False,
              fold_offset=0.0, crease_softness=0.08, roll_amount=0.0, roll_radius=0.18,
              roll_tightness=0.18, roll_from="END", roll_flip=False, roll_balance=0.0,
              roll_skew=0.0, roll_flare=0.0, stack_count=1, stack_gap=0.0, stack_jitter=0.3,
              stack_flip=False, band=False, band_count=1, band_position=0.5, band_direction="LENGTH", tear_depth=0.0, tear_detail=8.0, edge_curl=0.0,
              edge_curl_size=0.2, crumple=0.0, bend_axis="LENGTH", anchor="CENTER",
              curl_start=0.0, curl_start_size=0.1, curl_end=0.0, curl_end_size=0.15,
              lift_angle=0.0, lift_at=0.3, lift_softness=0.08, arch_count=0,
              arch_height=0.1, arch_width=0.03, arch_decay=0.85, arch_start=0.3, arch_lean=0.0,
              stack_fan=0.0, band_spacing=0.18, band_style="SINGLE")

PRESETS = {
    "FLAT":      ("Flat", {}),
    "FLYING":    ("Flying Bill", dict(wave_amount=38, wave_count=1.3, wave_phase=30, twist=25, cross_bend=12)),
    "RIBBON":    ("Wavy Ribbon", dict(wave_amount=55, wave_count=2.2, twist=60)),
    "HALF":      ("Folded in Half", dict(fold_count=1, fold_angle=172, crease_softness=0.06, anchor="START")),
    "HALF_OPEN": ("Half Open", dict(fold_count=1, fold_angle=95, crease_softness=0.1, cross_bend=8)),
    "TRIFOLD":   ("Tri-Fold (Z)", dict(fold_count=2, fold_angle=115, crease_softness=0.1, cross_bend=6)),
    "ACCORDION": ("Accordion", dict(fold_count=7, fold_angle=110, crease_softness=0.15)),
    "LENGTHWISE": ("Folded Lengthwise", dict(bend_axis="WIDTH", fold_count=1, fold_angle=120, crease_softness=0.1)),
    "ROLLED":    ("Rolled Cash", dict(roll_amount=0.82, roll_radius=0.2, roll_tightness=0.2,
                                       anchor="START")),
    "ROLL_TIGHT": ("Rolled Tight", dict(roll_amount=1.0, roll_radius=0.16, roll_tightness=0.16,
                                        anchor="START")),
    "SCROLL":    ("Scroll", dict(roll_amount=0.35, roll_from="BOTH", roll_radius=0.12, roll_tightness=0.2)),
    "PARCHMENT": ("Parchment Scroll", dict(roll_amount=0.34, roll_from="BOTH", roll_radius=0.06,
                                           roll_tightness=0.38, roll_skew=0.2, roll_flare=0.6,
                                           roll_balance=0.08,
                                           tear_depth=0.05, tear_detail=6.0, crumple=0.12,
                                           crumple_scale=4.0, res_bend=200, res_cross=40)),
    "STACK_FOLD": ("Folded Stack", dict(fold_count=1, fold_angle=178, crease_softness=0.05,
                                        anchor="START", stack_count=10, band=True)),
    "STACK_ROLL": ("Rolled Stack", dict(roll_amount=1.0, roll_radius=0.16, roll_tightness=0.2,
                                        anchor="START", stack_count=6, band=True, band_count=2,
                                        band_spacing=0.22)),
    "CURLED":    ("Curled Edges", dict(edge_curl=55, edge_curl_size=0.22, cross_bend=10)),
    "CRUMPLED":  ("Crumpled", dict(crumple=0.9, crumple_scale=3.5, crumple_sharp=0.7, wave_amount=10)),
    "RECEIPT_STAND": ("Receipt: Standing", dict(
        size_preset="RECEIPT_LONG", anchor="GROUND", res_bend=360, lift_angle=90, lift_at=0.03,
        lift_softness=0.05, curl_end=240, curl_end_size=0.2, cross_bend=10)),
    "RECEIPT_S":     ("Receipt: S-Curve", dict(
        size_preset="RECEIPT_LONG", anchor="GROUND", res_bend=360, lift_angle=90, lift_at=0.32,
        lift_softness=0.3, curl_start=110, curl_start_size=0.16, curl_end=170, curl_end_size=0.25,
        cross_bend=8)),
    "RECEIPT_ARCH":  ("Receipt: Arches", dict(
        size_preset="RECEIPT_LONG", anchor="GROUND", res_bend=500, arch_count=4, arch_height=0.13,
        arch_width=0.045, arch_decay=0.82, arch_start=0.22, arch_lean=8, curl_start=20,
        curl_start_size=0.06)),
    "WORN":      ("Used / Worn", dict(fold_count=1, fold_angle=18, crease_softness=0.02,
                                      crumple=0.25, crumple_scale=5.0, crumple_sharp=0.8, edge_curl=12)),
    "BUNDLE":    ("Bank Bundle", dict(stack_count=14, stack_jitter=0.04, band=True, band_style="STRAP")),
    "FAN":       ("Fanned Cash", dict(stack_count=7, stack_fan=70, stack_jitter=0.1, cross_bend=6,
                                      anchor="START")),
    "CARDS":     ("Playing Cards", dict(size_preset="CARD", stack_count=5, stack_fan=55, stack_jitter=0.0,
                                        anchor="START", cross_bend=4)),
    "STICKY":    ("Sticky Note", dict(size_preset="STICKY", curl_end=35, curl_end_size=0.3, anchor="START")),
    "TICKET":    ("Ticket", dict(size_preset="TICKET", cross_bend=8, curl_start=18, curl_start_size=0.15,
                                 wave_amount=6)),
}

CATEGORIES = {
    "MONEY":    ("Money", ["STACK_ROLL", "BUNDLE", "FAN", "STACK_FOLD", "FLYING", "ROLLED", "ROLL_TIGHT",
                           "HALF", "WORN", "CRUMPLED"]),
    "FOLDS":    ("Folds", ["HALF", "HALF_OPEN", "TRIFOLD", "ACCORDION", "LENGTHWISE", "STACK_FOLD"]),
    "ROLLS":    ("Rolls", ["ROLLED", "ROLL_TIGHT", "SCROLL", "PARCHMENT", "STACK_ROLL"]),
    "RECEIPTS": ("Receipts", ["RECEIPT_STAND", "RECEIPT_S", "RECEIPT_ARCH", "TICKET"]),
    "PAPER":    ("Paper", ["FLAT", "RIBBON", "CURLED", "CRUMPLED", "STICKY", "CARDS"]),
}


def apply_preset(obj, key, frame=None, with_size=False):
    global _SUSPEND
    p = obj.origa
    _SUSPEND = True
    try:
        shape = {**_RESET, **PRESETS[key][1]}
        # A shape never changes the sheet's size (unless asked); resolution only ever goes up.
        size = shape.pop("size_preset", None)
        if with_size and p.size_preset != "CUSTOM":
            p.size_preset = size or "USD"
            _apply_size(p)
        p.preset_key = key
        if shape.get("res_bend", 0) <= p.res_bend:
            shape.pop("res_bend", None)
        for k, v in shape.items():
            setattr(p, k, v)
    finally:
        _SUSPEND = False
    build_sheet(obj, frame)


# --------------------------------------------------------------------------
# Material
# --------------------------------------------------------------------------
def _set_material(obj, mat):
    if obj.data.materials:
        obj.data.materials[0] = mat
    else:
        obj.data.materials.append(mat)


def _paper_material(image=None, name="Origa Paper"):
    mat = bpy.data.materials.get(name) if image is None else None
    if mat is None:
        mat = bpy.data.materials.new(name if image is None else f"Origa {image.name}")
        mat.use_nodes = True
    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf:
        bsdf.inputs["Roughness"].default_value = 0.65
        if image is None:
            bsdf.inputs["Base Color"].default_value = (0.93, 0.93, 0.9, 1)
        else:
            tex = nt.nodes.new("ShaderNodeTexImage")
            tex.image = image
            tex.location = (bsdf.location.x - 320, bsdf.location.y)
            nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    return mat


# --------------------------------------------------------------------------
# Operators
# --------------------------------------------------------------------------
def _preset_items(self, context):
    return [(k, v[0], "") for k, v in PRESETS.items()]


def new_sheet(context, preset="FLAT", size="AUTO", name="Paper"):
    if size == "AUTO":
        size = PRESETS[preset][1].get("size_preset", "USD")
    me = bpy.data.meshes.new(name)
    obj = bpy.data.objects.new(name, me)
    context.collection.objects.link(obj)
    obj.location = context.scene.cursor.location
    p = obj.origa
    global _SUSPEND
    _SUSPEND = True
    p.is_paper = True
    p.size_preset = size
    _apply_size(p)
    _SUSPEND = False
    me.materials.append(_paper_material())
    apply_preset(obj, preset, context.scene.frame_current)
    return obj


class ORIGA_OT_add(bpy.types.Operator):
    bl_idname = "origa.add_sheet"
    bl_label = "Paper Sheet"
    bl_description = "Add a live paper / banknote sheet"
    bl_options = {"REGISTER", "UNDO"}

    preset: EnumProperty(name="Shape", items=_preset_items)
    size: EnumProperty(name="Size",
                       items=[("AUTO", "Shape's Default", "Bills for money shapes, long receipt for receipt shapes")]
                       + [(k, v[0], "") for k, v in SIZES.items()],
                       default="AUTO")

    def execute(self, context):
        for o in context.selected_objects:
            o.select_set(False)
        obj = new_sheet(context, self.preset, self.size)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        return {"FINISHED"}


class ORIGA_OT_preset(bpy.types.Operator):
    bl_idname = "origa.apply_preset"
    bl_label = "Apply Shape"
    bl_description = "Change the shape of the selected sheets. Their size and texture stay as they are"
    bl_options = {"REGISTER", "UNDO"}
    preset: EnumProperty(name="Shape", items=_preset_items)

    def execute(self, context):
        for obj in context.selected_objects:
            if obj.origa.is_paper:
                apply_preset(obj, self.preset, context.scene.frame_current)
        return {"FINISHED"}


class ORIGA_OT_make_paper(bpy.types.Operator):
    bl_idname = "origa.make_paper"
    bl_label = "Convert Plane to Paper"
    bl_description = "Turn the selected plane into a live Origa sheet using its size"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != "MESH":
            self.report({"ERROR"}, "Select a mesh plane")
            return {"CANCELLED"}
        dims = obj.dimensions
        a, b = sorted([dims.x, dims.y], reverse=True)
        if a < 1e-6:
            self.report({"ERROR"}, "Plane has no size")
            return {"CANCELLED"}
        global _SUSPEND
        _SUSPEND = True
        p = obj.origa
        p.is_paper = True
        p.size_preset = "CUSTOM"
        p.length, p.width = a, max(b, 1e-3)
        _SUSPEND = False
        obj.scale = (1, 1, 1)
        if not obj.data.materials:
            obj.data.materials.append(_paper_material())
        build_sheet(obj, context.scene.frame_current)
        return {"FINISHED"}


class ORIGA_OT_texture(bpy.types.Operator):
    bl_idname = "origa.load_texture"
    bl_label = "Load Texture"
    bl_description = "Put an image (front of a banknote, poster, etc.) on the selected sheets"
    bl_options = {"REGISTER", "UNDO"}
    filepath: StringProperty(subtype="FILE_PATH")
    filter_image: BoolProperty(default=True, options={"HIDDEN"})

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        img = bpy.data.images.load(self.filepath, check_existing=True)
        mat = _paper_material(img)
        for obj in context.selected_objects:
            if obj.type == "MESH":
                if obj.data.materials:
                    obj.data.materials[0] = mat
                else:
                    obj.data.materials.append(mat)
                if obj.origa.is_paper and obj.origa.edges != "CLEAN":
                    _apply_edge_material(obj)
        return {"FINISHED"}


class ORIGA_OT_rain(bpy.types.Operator):
    bl_idname = "origa.money_rain"
    bl_label = "Money Rain"
    bl_description = "Scatter many flying bills, each with its own shape"
    bl_options = {"REGISTER", "UNDO"}

    count: IntProperty(name="Count", default=20, min=1, max=500)
    spread: FloatProperty(name="Spread", default=8.0, min=0.1)
    height: FloatProperty(name="Height", default=6.0, min=0.0)
    variety: FloatProperty(name="Variety", default=1.0, min=0.0, max=2.0)
    animate: BoolProperty(name="Animate Flutter", default=True)
    fall: BoolProperty(name="Animate Falling", default=False)
    seed: IntProperty(name="Seed", default=1)
    def execute(self, context):
        rng = random.Random(self.seed)
        if self.animate or self.fall:
            _lock_for_render(context.scene)
        src = context.active_object if context.active_object and context.active_object.origa.is_paper else None
        size = src.origa.size_preset if src and src.origa.size_preset != "CUSTOM" else "USD"
        mat = src.active_material if src else None
        col = bpy.data.collections.new("Money Rain")
        context.scene.collection.children.link(col)
        base = context.scene.cursor.location.copy()
        scn = context.scene
        v = self.variety
        for i in range(self.count):
            me = bpy.data.meshes.new(f"Bill.{i:03d}")
            obj = bpy.data.objects.new(f"Bill.{i:03d}", me)
            col.objects.link(obj)
            p = obj.origa
            global _SUSPEND
            _SUSPEND = True
            p.is_paper = True
            p.size_preset = size
            if src:
                p.length = src.origa.length
            _apply_size(p)
            for k, val in _RESET.items():
                setattr(p, k, val)
            p.wave_amount = rng.uniform(15, 50) * v * rng.choice((-1, 1))
            p.wave_count = rng.uniform(0.6, 1.8)
            p.wave_phase = rng.uniform(0, 360)
            p.twist = rng.uniform(-50, 50) * v
            p.cross_bend = rng.uniform(-20, 20) * v
            if rng.random() < 0.25 * v:
                p.fold_count = 1
                p.fold_angle = rng.uniform(20, 90)
            p.res_bend = 72
            p.res_cross = 12
            p.flutter = self.animate
            p.flutter_speed = rng.uniform(0.8, 2.5) * rng.choice((-1, 1))
            p.twist_flutter = rng.uniform(5, 25)
            _SUSPEND = False
            me.materials.append(mat or _paper_material())
            obj.location = base + Vector((rng.uniform(-1, 1) * self.spread / 2,
                                          rng.uniform(-1, 1) * self.spread / 2,
                                          rng.uniform(0, self.height)))
            obj.rotation_euler = (rng.uniform(-0.8, 0.8), rng.uniform(-0.8, 0.8),
                                  rng.uniform(0, math.tau))
            build_sheet(obj, scn.frame_current)
            if self.fall:
                f0, f1 = scn.frame_start, scn.frame_end
                obj.keyframe_insert("location", frame=f0)
                obj.keyframe_insert("rotation_euler", frame=f0)
                obj.location.z -= self.height + 2.0
                obj.location.x += rng.uniform(-1, 1)
                obj.rotation_euler.z += rng.uniform(-3, 3)
                obj.keyframe_insert("location", frame=f1)
                obj.keyframe_insert("rotation_euler", frame=f1)
        return {"FINISHED"}


class ORIGA_OT_freeze(bpy.types.Operator):
    bl_idname = "origa.freeze"
    bl_label = "Freeze to Mesh"
    bl_description = "Stop live updates so you can edit the mesh by hand"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        for obj in context.selected_objects:
            obj.origa.is_paper = False
            obj.origa.flutter = False
        return {"FINISHED"}


# --------------------------------------------------------------------------
# Edges: Aged / Burnt / Wet colour the paper towards its edges
# --------------------------------------------------------------------------
EDGE_LOOK = {
    "AGED":  dict(color=(0.55, 0.40, 0.20, 1.0), lo=0.25, hi=1.0, amount=0.55, noise=0.25, rough=None),
    "BURNT": dict(color=(0.05, 0.03, 0.02, 1.0), lo=0.68, hi=0.9, amount=0.95, noise=0.35, rough=None),
    "WET":   dict(color=(0.10, 0.10, 0.09, 1.0), lo=-1.0, hi=2.0, amount=0.35, noise=0.0, rough=0.25),
}


def _apply_edge_material(obj):
    """Give the sheet a copy of its material that darkens towards the edges."""
    if obj is None or obj.type != "MESH" or not obj.data.materials:
        return
    p = obj.origa
    mat = obj.data.materials[0]
    if mat is None:
        return
    src = bpy.data.materials.get(mat.get("origa_src", "")) if mat.get("origa_src") else mat
    if src is None:
        src = mat
    if p.edges == "CLEAN":
        obj.data.materials[0] = src
        return
    name = f"{src.name} · {p.edges.title()}"
    new = bpy.data.materials.get(name)
    if new is None:
        new = src.copy()
        new.name = name
        new["origa_src"] = src.name
        look = EDGE_LOOK[p.edges]
        nt = new.node_tree
        bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if bsdf is not None:
            base_in = bsdf.inputs["Base Color"]
            if base_in.is_linked:
                base_src = base_in.links[0].from_socket
            else:
                rgb = nt.nodes.new("ShaderNodeRGB")
                rgb.outputs[0].default_value = base_in.default_value
                rgb.location = (bsdf.location.x - 700, bsdf.location.y + 200)
                base_src = rgb.outputs[0]
            attr = nt.nodes.new("ShaderNodeAttribute")
            attr.attribute_name = "origa_edge"
            attr.location = (bsdf.location.x - 900, bsdf.location.y - 250)
            fac = attr.outputs["Fac"]
            if look["noise"]:
                nz = nt.nodes.new("ShaderNodeTexNoise")
                nz.inputs["Scale"].default_value = 12.0
                nz.location = (bsdf.location.x - 900, bsdf.location.y - 450)
                add = nt.nodes.new("ShaderNodeMath")
                add.operation = "MULTIPLY_ADD"
                add.inputs[1].default_value = look["noise"]
                add.location = (bsdf.location.x - 700, bsdf.location.y - 400)
                nt.links.new(nz.outputs["Fac"], add.inputs[0])
                nt.links.new(fac, add.inputs[2])
                fac = add.outputs[0]
            mr = nt.nodes.new("ShaderNodeMapRange")
            mr.inputs["From Min"].default_value = look["lo"]
            mr.inputs["From Max"].default_value = look["hi"]
            mr.inputs["To Max"].default_value = look["amount"]
            mr.clamp = True
            mr.location = (bsdf.location.x - 500, bsdf.location.y - 300)
            nt.links.new(fac, mr.inputs["Value"])
            mix = nt.nodes.new("ShaderNodeMix")
            mix.data_type = "RGBA"
            mix.blend_type = "MULTIPLY" if p.edges == "WET" else "MIX"
            mix.location = (bsdf.location.x - 260, bsdf.location.y)
            nt.links.new(mr.outputs["Result"], mix.inputs[0])
            nt.links.new(base_src, mix.inputs[6])
            mix.inputs[7].default_value = look["color"]
            nt.links.new(mix.outputs[2], base_in)
            if look["rough"] is not None:
                bsdf.inputs["Roughness"].default_value = look["rough"]
        new.diffuse_color = tuple(0.5 * (a + b) for a, b in zip(src.diffuse_color, EDGE_LOOK[p.edges]["color"]))
    obj.data.materials[0] = new


# --------------------------------------------------------------------------
# Simple mode: shape picker, Random, Many at Once, Motion, Studio, My Looks
# --------------------------------------------------------------------------
_PREVIEWS = None
_PNUM = {k: i for i, k in enumerate(PRESETS)}
_SHAPE_ITEMS = []


def _active_paper(context=None):
    context = context or bpy.context
    obj = getattr(context, "active_object", None)
    if obj is not None and obj.type == "MESH" and obj.origa.is_paper:
        return obj
    return None


def _shape_items(self, context):
    cat = self.origa_cat if self else "MONEY"
    items = []
    for key in CATEGORIES[cat][1]:
        icon = _PREVIEWS[key].icon_id if (_PREVIEWS is not None and key in _PREVIEWS) else 0
        items.append((key, PRESETS[key][0], "", icon, _PNUM[key]))
    _SHAPE_ITEMS[:] = items
    return _SHAPE_ITEMS


def _shape_get(self):
    keys = CATEGORIES[self.origa_cat][1]
    obj = _active_paper()
    key = obj.origa.preset_key if obj else None
    return _PNUM[key if key in keys else keys[0]]


def _reapply_macros(obj, key):
    """Keep Wear and Edges when the shape changes."""
    p = obj.origa
    shape = PRESETS[key][1]
    vals = {}
    if p.wear > 0 and "crumple" not in shape:
        w = p.wear
        vals.update(crumple=w * 0.45, crumple_scale=5.0, crumple_sharp=0.8, edge_curl=w * 18.0)
    if p.edges != "CLEAN" and "tear_depth" not in shape:
        vals["tear_depth"] = EDGE_TEAR[p.edges]
    if vals:
        _set_many(p, vals)
        build_sheet(obj, bpy.context.scene.frame_current)


def _use_shape(obj, key):
    p = obj.origa
    targets = _group_sources(p.group) if p.is_member else [obj]
    for t in targets:
        apply_preset(t, key, bpy.context.scene.frame_current, with_size=True)
        _reapply_macros(t, key)
    if p.is_member and targets:
        vals = _shape_values(targets[0].origa)
        by_name = {s.name: s for s in targets}
        for m in _group_objs(p.group):
            if m.origa.is_member:
                _set_many(m.origa, vals)
                src = by_name.get(m.origa.pile_src)
                if src is not None and bool(m.children) != bool(src.children):
                    _sync_children(m, src)


def _shape_set(self, value):
    key = list(PRESETS)[value]
    obj = _active_paper()
    if obj is not None:
        _use_shape(obj, key)


class ORIGA_OT_step_shape(bpy.types.Operator):
    bl_idname = "origa.step_shape"
    bl_label = "Next Shape"
    bl_description = "Show the next or previous shape in this category"
    bl_options = {"REGISTER", "UNDO"}
    step: IntProperty(default=1)

    def execute(self, context):
        obj = _active_paper(context)
        if obj is None:
            return {"CANCELLED"}
        keys = CATEGORIES[context.window_manager.origa_cat][1]
        cur = obj.origa.preset_key
        i = keys.index(cur) if cur in keys else -1 if self.step > 0 else 0
        _use_shape(obj, keys[(i + self.step) % len(keys)])
        return {"FINISHED"}


class ORIGA_OT_randomize(bpy.types.Operator):
    bl_idname = "origa.randomize"
    bl_label = "Random"
    bl_description = "Pick a random shape and look from this category. Press again for another"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = _active_paper(context)
        if obj is None:
            return {"CANCELLED"}
        rng = random.Random()
        keys = CATEGORIES[context.window_manager.origa_cat][1]
        _use_shape(obj, rng.choice(keys))
        p = obj.origa
        vals = dict(seed=rng.randint(0, 999))
        if p.stack_count > 1:
            vals["stack_jitter"] = round(rng.uniform(0.0, 0.8), 2)
        _set_many(p, vals)
        p.wear = round(rng.uniform(0.0, 0.35), 2)
        if p.band:
            p.band_style = rng.choice(["SINGLE", "WOUND", "CROSSED", "CORD", "STRAP"])
        build_sheet(obj, context.scene.frame_current)
        return {"FINISHED"}


# ---- groups: copies that follow a few live "source" sheets ----
_GROUP_SKIP = {"rna_type", "name", "is_paper", "band_name", "bend_len", "group", "is_member",
               "pile_src", "seed", "band_cross_pos"}


def _new_group_id():
    return "g%08x" % random.getrandbits(32)


def _group_objs(g):
    return [o for o in bpy.data.objects if o.type == "MESH" and o.origa.group == g]


def _group_sources(g):
    return [o for o in _group_objs(g) if not o.origa.is_member and o.origa.is_paper]


def _shape_values(p):
    vals = {}
    for prop in p.bl_rna.properties:
        k = prop.identifier
        if k in _GROUP_SKIP or prop.is_readonly:
            continue
        v = getattr(p, k)
        if isinstance(v, (int, float, str, bool)):
            vals[k] = v
    return vals


def _sync_children(member, src):
    """Give a copy the same band/strap as its source."""
    for ch in list(member.children):
        bpy.data.objects.remove(ch)
    col = member.users_collection[0] if member.users_collection else bpy.context.scene.collection
    for ch in src.children:
        c2 = ch.copy()
        col.objects.link(c2)
        c2.parent = member


def _group_propagate(member):
    """An edit on any copy goes to every source sheet of its group."""
    g = member.origa.group
    vals = _shape_values(member.origa)
    frame = bpy.context.scene.frame_current
    srcs = _group_sources(g)
    for src in srcs:
        _set_many(src.origa, vals)
        build_sheet(src, frame)
        if src.origa.edges != "CLEAN" or (src.data.materials and src.data.materials[0]
                                          and src.data.materials[0].get("origa_src")):
            _apply_edge_material(src)
    by_name = {s.name: s for s in srcs}
    for m in _group_objs(g):
        if m.origa.is_member and m is not member:
            _set_many(m.origa, vals)
        if m.origa.is_member:
            src = by_name.get(m.origa.pile_src)
            if src is not None and bool(m.children) != bool(src.children):
                _sync_children(m, src)


def _copy_with_children(src, col, group=None):
    """A copy that shares src's mesh and joins src's group, so it stays editable."""
    new = src.copy()
    col.objects.link(new)
    global _SUSPEND
    _SUSPEND = True
    if not src.origa.group:
        src.origa.group = group or _new_group_id()
    new.origa.group = src.origa.group
    new.origa.is_member = True
    new.origa.is_paper = True
    new.origa.pile_src = src.name
    new.origa.flutter = False
    new.origa["band_name"] = ""
    _SUSPEND = False
    for ch in src.children:
        c2 = ch.copy()
        col.objects.link(c2)
        c2.parent = new
    return new


def _new_collection(context, name):
    col = bpy.data.collections.new(name)
    context.scene.collection.children.link(col)
    return col


def _make_variants(context, obj, n, rng):
    """A few versions of the sheet (new seed, messiness, band crossing), frozen."""
    parts = bpy.data.collections.get("Origa Pile Parts")
    if parts is None:
        parts = bpy.data.collections.new("Origa Pile Parts")
        context.scene.collection.children.link(parts)
    g = _new_group_id()
    out = []
    for i in range(max(1, n)):
        t = obj.copy()
        t.data = obj.data.copy()
        parts.objects.link(t)
        p = t.origa
        vals = dict(group=g, is_member=False, pile_src="", band_name="")
        if i:
            vals.update(seed=rng.randint(0, 9999), band_cross_pos=rng.random(),
                        stack_jitter=min(1.0, p.stack_jitter + rng.uniform(0.0, 0.3)))
        _set_many(p, vals)
        build_sheet(t, context.scene.frame_current)
        for ch in t.children:
            for c in list(ch.users_collection):
                c.objects.unlink(ch)
            parts.objects.link(ch)
        out.append(t)
    parts.hide_viewport = True
    parts.hide_render = True
    return out


def _settle(context, objs, floor_z, walls=None, frames=140):
    """Drop the objects with rigid-body physics, keep where they land, remove the physics."""
    scn = context.scene
    added_world = scn.rigidbody_world is None
    if added_world:
        bpy.ops.rigidbody.world_add()
    rbw = scn.rigidbody_world
    old_coll = rbw.collection
    helpers = []
    size = max(max(o.dimensions) for o in objs)

    def passive(name, loc, dims):
        me = bpy.data.meshes.new(name)
        hx, hy, hz = dims[0] / 2, dims[1] / 2, dims[2] / 2
        v = [(x, y, z) for x in (-hx, hx) for y in (-hy, hy) for z in (-hz, hz)]
        f = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
        me.from_pydata(v, [], f)
        h = bpy.data.objects.new(name, me)
        scn.collection.objects.link(h)
        h.location = loc
        helpers.append(h)
        return h

    ctr = sum((o.location for o in objs), Vector()) / len(objs)
    t = size * 2.0                                   # solid blocks, so nothing slips through
    passive("Origa Floor", (ctr.x, ctr.y, floor_z - t / 2), (size * 80, size * 80, t))
    if walls:
        hw, hgt = walls, size * 40
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            dims = (t, hw * 2 + 2 * t, hgt) if dx else (hw * 2 + 2 * t, t, hgt)
            passive("Origa Wall", (ctr.x + dx * (hw + t / 2), ctr.y + dy * (hw + t / 2), floor_z + hgt / 2), dims)
    for o in context.selected_objects:
        o.select_set(False)
    for h in helpers:
        h.select_set(True)
    context.view_layer.objects.active = helpers[0]
    bpy.ops.rigidbody.objects_add(type="PASSIVE")
    for h in helpers:
        h.select_set(False)
        h.rigid_body.collision_shape = "BOX"
        h.rigid_body.friction = 0.9
    for o in objs:
        o.select_set(True)
    context.view_layer.objects.active = objs[0]
    bpy.ops.rigidbody.objects_add(type="ACTIVE")
    for o in objs:
        rb = o.rigid_body
        rb.collision_shape = "CONVEX_HULL"
        rb.friction = 0.85
        rb.restitution = 0.0
        rb.linear_damping = 0.35
        rb.angular_damping = 0.5
        rb.collision_margin = 0.0
    f0 = scn.frame_current
    rbw.point_cache.frame_start = f0
    rbw.point_cache.frame_end = f0 + frames
    for f in range(f0, f0 + frames + 1):
        scn.frame_set(f)
    bpy.ops.object.visual_transform_apply()
    bpy.ops.rigidbody.objects_remove()
    scn.frame_set(f0)
    for h in helpers:
        me = h.data
        bpy.data.objects.remove(h)
        bpy.data.meshes.remove(me)
    if added_world:
        bpy.ops.rigidbody.world_remove()


class ORIGA_OT_group_select(bpy.types.Operator):
    bl_idname = "origa.group_select"
    bl_label = "Select All"
    bl_description = "Select every copy in this group"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = context.active_object
        if obj is None or not obj.origa.group:
            return {"CANCELLED"}
        for o in _group_objs(obj.origa.group):
            if o.origa.is_member and o.visible_get():
                o.select_set(True)
        return {"FINISHED"}


class ORIGA_OT_group_split(bpy.types.Operator):
    bl_idname = "origa.group_split"
    bl_label = "Separate Selected"
    bl_description = ("Split the selected copies into their own group, so your edits change only them. "
                      "Each keeps its own variation")
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        members = [o for o in context.selected_objects if o.type == "MESH" and o.origa.is_member]
        if not members:
            self.report({"ERROR"}, "Select some copies first")
            return {"CANCELLED"}
        g2 = _new_group_id()
        made = {}
        frame = context.scene.frame_current
        for m in members:
            src = bpy.data.objects.get(m.origa.pile_src)
            if src is None:
                continue
            if src.name not in made:
                ns = src.copy()
                ns.data = src.data.copy()
                for c in src.users_collection:
                    c.objects.link(ns)
                _set_many(ns.origa, dict(group=g2, band_name="", is_member=False))
                build_sheet(ns, frame)
                made[src.name] = ns
            ns = made[src.name]
            m.data = ns.data
            _set_many(m.origa, dict(group=g2, pile_src=ns.name))
            _sync_children(m, ns)
        self.report({"INFO"}, f"{len(members)} copies now change on their own")
        return {"FINISHED"}


class ORIGA_OT_make_editable(bpy.types.Operator):
    bl_idname = "origa.make_editable"
    bl_label = "Make Editable"
    bl_description = ("Bring frozen Origa copies (from a pile, fill or packed layout made with an older version) "
                      "back to life. All copies that share a shape become one editable group")
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        picked = [o for o in context.selected_objects
                  if o.type == "MESH" and not o.origa.is_paper and o.origa.bend_len > 0]
        if not picked:
            self.report({"ERROR"}, "Select a frozen Origa sheet")
            return {"CANCELLED"}
        # everything in the same pile / layout as the picked sheets comes along
        for o in list(picked):
            for c in o.users_collection:
                picked += [x for x in c.objects if x.type == "MESH" and not x.origa.is_paper
                           and x.origa.bend_len > 0 and x.parent is None and x not in picked]
        meshes = {o.data for o in picked}
        g = _new_group_id()
        frame = context.scene.frame_current
        n = 0
        for me in meshes:
            users = [o for o in bpy.data.objects
                     if o.type == "MESH" and o.data == me and not o.origa.is_paper and o.parent is None]
            if not users:
                continue
            src = users[0]
            for ch in list(src.children):
                bpy.data.objects.remove(ch)
            _set_many(src.origa, dict(is_paper=True, is_member=False, group=g, pile_src="", band_name=""))
            build_sheet(src, frame)
            for m in users[1:]:
                _set_many(m.origa, dict(is_paper=True, is_member=True, group=g, pile_src=src.name,
                                        band_name="", flutter=False))
                _sync_children(m, src)
            n += len(users)
        self.report({"INFO"}, f"{n} sheets are editable again, as one group")
        return {"FINISHED"}


class ORIGA_OT_pile(bpy.types.Operator):
    bl_idname = "origa.make_pile"
    bl_label = "Make Pile"
    bl_description = ("Drop copies of this sheet so they land on each other, like a heap of cash. "
                      "Uses a few variations so no two look the same")
    bl_options = {"REGISTER", "UNDO"}
    count: IntProperty(name="Count", default=40, min=2, max=400)
    spread: FloatProperty(name="Spread", default=0.5, min=0.05, max=3.0)
    variety: IntProperty(name="Variations", default=4, min=1, max=8)
    settle: BoolProperty(name="Settle with Physics", default=True,
                         description="Let the copies fall and rest on each other instead of overlapping")
    fill: BoolProperty(name="Fill a Box", default=False,
                       description="Drop them inside invisible walls for a dense, wall-to-wall heap")
    seed: IntProperty(name="Seed", default=1)

    def invoke(self, context, event):
        wm = context.window_manager
        self.count, self.spread = wm.origa_pile_count, wm.origa_pile_spread
        self.fill = wm.origa_many == "FILL"
        return self.execute(context)

    def execute(self, context):
        obj = _active_paper(context)
        if obj is None:
            self.report({"ERROR"}, "Select an Origa sheet")
            return {"CANCELLED"}
        rng = random.Random(self.seed)
        col = _new_collection(context, "Origa Pile")
        variants = _make_variants(context, obj, self.variety, rng)
        d = obj.dimensions
        size = max(d.x, d.y, d.z)
        base = obj.matrix_world.translation.copy()
        floor_z = min((obj.matrix_world @ Vector(c)).z for c in obj.bound_box)
        if self.fill:
            # wide enough that the copies settle about two layers deep
            foot = max(d.x * d.y, size * size * 0.25)
            half = max(size * 0.6, math.sqrt(self.count * foot / 1.6) / 2)
            R = half * 0.9
        else:
            half = None
            R = size * (0.6 + self.spread * 2.0)
        copies = []
        # drop points on a grid one sheet apart, so nothing starts inside anything else
        cell = size * 1.05
        n_side = max(1, int(2 * R / cell))
        spots = [((ix + 0.5) * cell - n_side * cell / 2, (iy + 0.5) * cell - n_side * cell / 2)
                 for ix in range(n_side) for iy in range(n_side)]
        spots = [q for q in spots if self.fill or math.hypot(*q) <= R + cell * 0.5] or [(0.0, 0.0)]
        for i in range(self.count):
            new = _copy_with_children(rng.choice(variants), col)
            if self.settle:
                layer, k = divmod(i, len(spots))
                if k == 0:
                    rng.shuffle(spots)
                sx, sy = spots[k]
                j = cell * 0.08
                new.location = base + Vector((sx + rng.uniform(-j, j), sy + rng.uniform(-j, j), 0))
                new.location.z = floor_z + cell * (0.7 + layer)
                new.rotation_euler = (rng.uniform(0, math.tau), rng.uniform(0, math.tau), rng.uniform(0, math.tau))
            else:
                r, a = math.sqrt(rng.random()) * R, rng.uniform(0, math.tau)
                H = max(d.z, size * 0.03) * math.sqrt(self.count) * 0.55
                new.location = base + Vector((math.cos(a) * r, math.sin(a) * r, H * (1.0 - r / R) ** 1.3))
                new.rotation_euler = (rng.uniform(-0.18, 0.18), rng.uniform(-0.18, 0.18), rng.uniform(0, math.tau))
            copies.append(new)
        if self.settle:
            context.view_layer.update()
            _settle(context, copies, floor_z, walls=half)
        return {"FINISHED"}


class ORIGA_OT_pack(bpy.types.Operator):
    bl_idname = "origa.pack"
    bl_label = "Pack Neatly"
    bl_description = "Lay copies of this sheet out in neat rows and layers, like stacks in a case"
    bl_options = {"REGISTER", "UNDO"}
    count: IntProperty(name="Count", default=24, min=2, max=500)

    def invoke(self, context, event):
        self.count = context.window_manager.origa_pack_count
        return self.execute(context)

    def execute(self, context):
        obj = _active_paper(context)
        if obj is None:
            self.report({"ERROR"}, "Select an Origa sheet")
            return {"CANCELLED"}
        rng = random.Random(3)
        col = _new_collection(context, "Origa Packed")
        d = obj.dimensions
        per = min(self.count, 12)
        cols = max(1, round(math.sqrt(per * d.y / max(d.x, 1e-6))))
        rows = math.ceil(per / cols)
        base = obj.matrix_world.translation.copy()
        for i in range(self.count):
            lay, rest = divmod(i, cols * rows)
            r, c = divmod(rest, cols)
            new = _copy_with_children(obj, col)
            new.location = base + Vector(((c - (cols - 1) / 2) * d.x * 1.04,
                                          (r - (rows - 1) / 2) * d.y * 1.06,
                                          lay * max(d.z, 1e-3) * 1.02))
            new.rotation_euler = (0, 0, rng.uniform(-0.03, 0.03))
        return {"FINISHED"}


class ORIGA_OT_money_gun(bpy.types.Operator):
    bl_idname = "origa.money_gun"
    bl_label = "Money Gun"
    bl_description = "Shoot copies of this sheet out in a spray, animated from the current frame"
    bl_options = {"REGISTER", "UNDO"}
    count: IntProperty(name="Count", default=30, min=1, max=300)
    speed: FloatProperty(name="Speed", default=1.0, min=0.1, max=5.0)
    spread: FloatProperty(name="Spread", default=25.0, min=0.0, max=90.0, subtype="NONE")
    every: IntProperty(name="Frames Between", default=2, min=1, max=30)
    seed: IntProperty(name="Seed", default=1)

    def execute(self, context):
        obj = _active_paper(context)
        if obj is None:
            self.report({"ERROR"}, "Select an Origa sheet")
            return {"CANCELLED"}
        scn = context.scene
        fps = scn.render.fps / max(scn.render.fps_base, 1e-6)
        rng = random.Random(self.seed)
        col = _new_collection(context, "Money Gun")
        size = max(obj.dimensions.x, obj.dimensions.y, 1e-3)
        mw = obj.matrix_world
        origin = mw.translation.copy()
        fwd = (mw.to_3x3() @ Vector((1, 0, 0))).normalized()
        up = Vector((0, 0, 1))
        side = fwd.cross(up)
        if side.length < 1e-4:
            side = Vector((1, 0, 0))
        side.normalize()
        g = Vector((0, 0, -size * 4.0))
        f_start = scn.frame_current
        life = int(fps * 2.2)
        spread = math.radians(self.spread)
        for i in range(self.count):
            new = _copy_with_children(obj, col)
            f0 = f_start + i * self.every
            yaw, pitch = rng.uniform(-spread, spread), rng.uniform(0.15, 0.15 + spread)
            dirv = (fwd * math.cos(yaw) + side * math.sin(yaw)) * math.cos(pitch) + up * math.sin(pitch)
            v = dirv.normalized() * size * 6.0 * self.speed * rng.uniform(0.8, 1.2)
            spin = Vector((rng.uniform(-6, 6), rng.uniform(-6, 6), rng.uniform(-3, 3)))
            rot0 = Vector(obj.rotation_euler)
            new.hide_viewport = new.hide_render = True
            new.keyframe_insert("hide_viewport", frame=f0 - 1)
            new.keyframe_insert("hide_render", frame=f0 - 1)
            new.hide_viewport = new.hide_render = False
            new.keyframe_insert("hide_viewport", frame=f0)
            new.keyframe_insert("hide_render", frame=f0)
            drag = 0.6
            for step in range(0, life + 1, 3):
                t = step / fps
                k = (1 - math.exp(-drag * t)) / drag
                new.location = origin + v * k + g * (0.5 * t * t) * 0.6
                new.rotation_euler = rot0 + spin * t
                new.keyframe_insert("location", frame=f0 + step)
                new.keyframe_insert("rotation_euler", frame=f0 + step)
        scn.frame_end = max(scn.frame_end, f_start + self.count * self.every + life)
        return {"FINISHED"}


# ---- Animation presets: Roll Up / Unroll, Fold Open / Shut, Fan Open, Falling Bill ----
ANIMS = [("ROLL_UP", "Roll Up", "The note rolls itself up from one end"),
         ("UNROLL", "Unroll", "The roll unrolls across the table"),
         ("FOLD_OPEN", "Fold Open", "A folded note opens up"),
         ("FOLD_SHUT", "Fold Shut", "A flat note folds shut"),
         ("FAN_OPEN", "Fan Open", "A stack spreads into a hand of notes"),
         ("FALL", "Falling Bill", "Glides and tumbles down like real paper, landing where it is now")]
EASES = [("SMOOTH", "Smooth", "Ease in and out"),
         ("SNAPPY", "Snappy", "Quick, with a little overshoot at the end"),
         ("LINEAR", "Linear", "Constant speed")]


def _anim_targets(context):
    """(sheets whose sliders animate, objects that move). For a group: its sources and its copies."""
    obj = _active_paper(context)
    if obj is None:
        return [], []
    if obj.origa.is_member:
        g = obj.origa.group
        return _group_sources(g), [o for o in _group_objs(g) if o.origa.is_member]
    sel = [o for o in context.selected_objects
           if o.type == "MESH" and o.origa.is_paper and not o.origa.is_member] or [obj]
    return sel, sel


def _ease_curves(obj, prefixes, ease, loop):
    ad = obj.animation_data
    if not ad or not ad.action:
        return
    for fc in _fcurves(ad.action):
        if not any(fc.data_path.startswith(px) for px in prefixes):
            continue
        for kp in fc.keyframe_points:
            if ease == "LINEAR":
                kp.interpolation = "LINEAR"
            elif ease == "SNAPPY":
                kp.interpolation = "BACK"
                kp.easing = "EASE_OUT"
                kp.back = 1.3
            else:
                kp.interpolation = "BEZIER"
                kp.handle_left_type = kp.handle_right_type = "AUTO_CLAMPED"
        fc.update()
        if loop and not any(m.type == "CYCLES" for m in fc.modifiers):
            fc.modifiers.new("CYCLES")


def _key_values(obj, path, a, b, f0, length, loop):
    p = obj.origa
    for val, fr in ([(a, f0), (b, f0 + length), (a, f0 + 2 * length)] if loop else [(a, f0), (b, f0 + length)]):
        _set_many(p, {path: val})
        p.keyframe_insert(path, frame=fr)


class ORIGA_OT_animate(bpy.types.Operator):
    bl_idname = "origa.animate"
    bl_label = "Add Animation"
    bl_description = ("Animate the selected sheets, starting at the current frame. "
                      "On a pile, every copy moves, a few frames apart")
    bl_options = {"REGISTER", "UNDO"}
    kind: EnumProperty(name="Animation", items=ANIMS, default="ROLL_UP")
    length: IntProperty(name="Frames", default=48, min=4, max=2000)
    ease: EnumProperty(name="Easing", items=EASES, default="SMOOTH")
    loop: BoolProperty(name="Loop", default=False, description="Play forward and back, over and over")
    stagger: IntProperty(name="Stagger", default=4, min=0, max=200,
                         description="Frames between one sheet (or copy) starting and the next")

    def execute(self, context):
        # settings not passed in come from the panel
        wm = context.window_manager
        for k, w in (("kind", "origa_anim"), ("length", "origa_anim_len"), ("ease", "origa_anim_ease"),
                     ("loop", "origa_anim_loop"), ("stagger", "origa_anim_stagger")):
            if not self.properties.is_property_set(k):
                setattr(self, k, getattr(wm, w))
        sheets, movers = _anim_targets(context)
        if not sheets:
            self.report({"ERROR"}, "Select an Origa sheet")
            return {"CANCELLED"}
        scn = context.scene
        f0 = scn.frame_current
        L = self.length
        end = f0
        if self.kind == "FALL":
            for i, o in enumerate(sorted(movers, key=lambda x: x.name)):
                end = max(end, self._fall(o, f0 + i * self.stagger, L, i))
        else:
            for i, t in enumerate(sorted(sheets, key=lambda x: x.name)):
                s = f0 + i * self.stagger
                p = t.origa
                if self.kind in ("ROLL_UP", "UNROLL"):
                    r = p.roll_amount if p.roll_amount > 0.05 else 1.0
                    a, b = (0.0, r) if self.kind == "ROLL_UP" else (r, 0.0)
                    _key_values(t, "roll_amount", a, b, s, L, self.loop)
                    path = "origa.roll_amount"
                elif self.kind in ("FOLD_OPEN", "FOLD_SHUT"):
                    if p.fold_count == 0:
                        _set_many(p, {"fold_count": 1})
                    shut = p.fold_angle if p.fold_angle > 90 else 172.0
                    a, b = (shut, 6.0) if self.kind == "FOLD_OPEN" else (6.0, shut)
                    _key_values(t, "fold_angle", a, b, s, L, self.loop)
                    path = "origa.fold_angle"
                else:
                    if p.stack_count < 2:
                        _set_many(p, {"stack_count": 6})
                    fan = p.stack_fan if abs(p.stack_fan) > 5 else 70.0
                    _key_values(t, "stack_fan", 0.0, fan, s, L, self.loop)
                    path = "origa.stack_fan"
                _ease_curves(t, [path], self.ease, self.loop)
                end = max(end, s + L * (2 if self.loop else 1))
            _lock_for_render(scn)
        scn.frame_end = max(scn.frame_end, end)
        scn.frame_set(f0)
        return {"FINISHED"}

    def _fall(self, o, s, L, i):
        """Side-to-side glide and tumble, landing exactly where the sheet is now."""
        rng = random.Random(o.name)
        rest_loc = o.location.copy()
        rest_rot = Vector(o.rotation_euler)
        size = max(max(o.dimensions), 1e-3)
        H = size * 5.0
        swings = rng.uniform(2.0, 3.2)
        amp = size * rng.uniform(0.6, 0.9)
        yaw = rng.uniform(-1.2, 1.2)
        side = Vector((math.cos(rest_rot.z), math.sin(rest_rot.z), 0.0))
        for step in range(0, L + 1, 2):
            u = step / L
            ph = 2 * math.pi * swings * u
            fade = (1.0 - u) ** 0.6
            drop = 1.0 - (u * u * (3 - 2 * u))
            o.location = rest_loc + side * (amp * math.sin(ph) * fade) + Vector((0, 0, H * drop))
            o.location.z += size * 0.25 * abs(math.cos(ph)) * fade      # glide lifts at each turn
            o.rotation_euler = (rest_rot.x + 0.25 * math.sin(ph * 0.5) * fade,
                                rest_rot.y + 0.65 * math.cos(ph) * fade,
                                rest_rot.z + yaw * (1.0 - u))
            o.keyframe_insert("location", frame=s + step)
            o.keyframe_insert("rotation_euler", frame=s + step)
        o.location, o.rotation_euler = rest_loc, rest_rot
        o.keyframe_insert("location", frame=s + L)
        o.keyframe_insert("rotation_euler", frame=s + L)
        _ease_curves(o, ["location", "rotation_euler"], "LINEAR", False)
        return s + L


class ORIGA_OT_anim_clear(bpy.types.Operator):
    bl_idname = "origa.anim_clear"
    bl_label = "Clear Animation"
    bl_description = "Remove all keyframes from the selected sheets (and, on a pile, from all its copies)"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        sheets, movers = _anim_targets(context)
        for o in set(sheets) | set(movers):
            o.animation_data_clear()
            if o.origa.is_paper and not o.origa.is_member:
                build_sheet(o, context.scene.frame_current)
        return {"FINISHED"}


def _draw_anim(lay, context):
    wm = context.window_manager
    b = lay.box()
    b.label(text="Animate", icon="ANIM")
    b.prop(wm, "origa_anim", text="")
    r = b.row(align=True)
    r.prop(wm, "origa_anim_len")
    if wm.origa_anim != "FALL":
        r.prop(wm, "origa_anim_ease", text="")
    r = b.row(align=True)
    r.prop(wm, "origa_anim_stagger")
    if wm.origa_anim != "FALL":
        r.prop(wm, "origa_anim_loop", toggle=True)
    r = b.row(align=True)
    r.operator("origa.animate", icon="PLAY")
    r.operator("origa.anim_clear", text="", icon="TRASH")


def _look_at(obj, target):
    obj.rotation_euler = (target - obj.location).to_track_quat("-Z", "Y").to_euler()


class ORIGA_OT_studio(bpy.types.Operator):
    bl_idname = "origa.add_studio"
    bl_label = "Add Studio"
    bl_description = "Add a curved backdrop, soft lights and a camera framed on the selected sheet"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        wm = context.window_manager
        obj = context.active_object
        if obj is None:
            self.report({"ERROR"}, "Select the object to shoot")
            return {"CANCELLED"}
        pts = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
        for ch in obj.children:
            pts += [ch.matrix_world @ Vector(c) for c in ch.bound_box]
        lo = Vector((min(q.x for q in pts), min(q.y for q in pts), min(q.z for q in pts)))
        hi = Vector((max(q.x for q in pts), max(q.y for q in pts), max(q.z for q in pts)))
        ctr = (lo + hi) / 2
        R = max((hi - lo).length / 2, 1e-3)
        old = bpy.data.collections.get("Origa Studio")
        if old is not None:
            for o in list(old.objects):
                bpy.data.objects.remove(o)
            bpy.data.collections.remove(old)
        col = _new_collection(context, "Origa Studio")
        # backdrop: floor sweeping up into a wall behind the subject
        floor_z = lo.z - R * 0.02
        D, Rc, Hh, Wd = R * 6, R * 2.5, R * 6, R * 14
        prof = [(-D, 0.0)]
        for k in range(13):
            a = k / 12 * math.pi / 2
            prof.append((R * 1.5 + Rc * math.sin(a), Rc * (1 - math.cos(a))))
        prof.append((R * 1.5 + Rc, Hh))
        verts, faces = [], []
        for x in (-Wd / 2, Wd / 2):
            for (y, z) in prof:
                verts.append((ctr.x + x, ctr.y + y, floor_z + z))
        n = len(prof)
        for k in range(n - 1):
            faces.append((k, k + 1, n + k + 1, n + k))
        me = bpy.data.meshes.new("Origa Backdrop")
        me.from_pydata(verts, [], faces)
        me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
        bd = bpy.data.objects.new("Origa Backdrop", me)
        col.objects.link(bd)
        mat = bpy.data.materials.get("Origa Backdrop") or bpy.data.materials.new("Origa Backdrop")
        mat.use_nodes = True
        b = next((nd for nd in mat.node_tree.nodes if nd.type == "BSDF_PRINCIPLED"), None)
        c = (*wm.origa_backdrop, 1.0)
        if b:
            b.inputs["Base Color"].default_value = c
            b.inputs["Roughness"].default_value = 0.65
        mat.diffuse_color = c
        me.materials.append(mat)
        # lights
        for name, pos, power, size in (("Key", (-3, -3, 4), 220, 3), ("Fill", (4, -2, 2), 60, 4),
                                       ("Rim", (0, 4, 4), 110, 2.5)):
            ld = bpy.data.lights.new(f"Origa {name}", "AREA")
            ld.energy = power * R * R
            ld.size = size * R
            lo_ = bpy.data.objects.new(f"Origa {name}", ld)
            col.objects.link(lo_)
            lo_.location = ctr + Vector(pos) * R
            _look_at(lo_, ctr)
        # camera
        cd = bpy.data.cameras.new("Origa Camera")
        cam = bpy.data.objects.new("Origa Camera", cd)
        col.objects.link(cam)
        shot = wm.origa_cam
        if shot == "TOP":
            cam.location, cd.lens = ctr + Vector((0, -0.01, 7.5)) * R, 50
        elif shot == "CLOSE":
            cam.location, cd.lens = ctr + Vector((1.4, -2.8, 1.1)) * R, 70
        else:
            cam.location, cd.lens = ctr + Vector((0, -5.5, 2.2)) * R, 50
        _look_at(cam, ctr)
        context.scene.camera = cam
        return {"FINISHED"}


# ---- My Looks: saved slider settings you can reuse on any sheet ----
_LOOK_SKIP = {"rna_type", "name", "is_paper", "band_name", "bend_len", "length", "width", "group", "is_member", "pile_src",
              "size_preset", "keep_shape", "flutter", "edges", "wear"}


def _looks_path():
    import os
    try:
        folder = bpy.utils.extension_path_user(__package__, create=True)
    except Exception:
        folder = bpy.utils.user_resource("CONFIG", path="origa", create=True)
    return os.path.join(folder, "looks.json")


def _load_looks():
    import json
    import os
    path = _looks_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_looks(data):
    import json
    with open(_looks_path(), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)


class ORIGA_OT_look_save(bpy.types.Operator):
    bl_idname = "origa.look_save"
    bl_label = "Save This Look"
    bl_description = "Save this sheet's shape and settings so you can reuse them on any sheet, in any file"
    name: StringProperty(name="Name", default="My Look")

    def invoke(self, context, event):
        obj = _active_paper(context)
        if obj is not None:
            self.name = PRESETS.get(obj.origa.preset_key, ("My Look",))[0]
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        obj = _active_paper(context)
        if obj is None:
            return {"CANCELLED"}
        p = obj.origa
        vals = {}
        for prop in p.bl_rna.properties:
            k = prop.identifier
            if k in _LOOK_SKIP or prop.is_readonly:
                continue
            v = getattr(p, k)
            if isinstance(v, (int, float, str, bool)):
                vals[k] = v
        vals["wear"] = p.wear
        vals["edges"] = p.edges
        data = _load_looks()
        data[self.name.strip() or "My Look"] = vals
        _save_looks(data)
        return {"FINISHED"}


class ORIGA_OT_look_apply(bpy.types.Operator):
    bl_idname = "origa.look_apply"
    bl_label = "Use Look"
    bl_description = "Apply this saved look to the selected sheets"
    bl_options = {"REGISTER", "UNDO"}
    name: StringProperty()

    def execute(self, context):
        vals = _load_looks().get(self.name)
        if not vals:
            return {"CANCELLED"}
        for obj in context.selected_objects:
            if obj.type == "MESH" and obj.origa.is_paper:
                p = obj.origa
                rest = {k: v for k, v in vals.items() if k not in ("wear", "edges") and hasattr(p, k)}
                _set_many(p, rest)
                _set_many(p, {"wear": vals.get("wear", 0.0)})
                p.edges = vals.get("edges", "CLEAN")
                if p.is_member:
                    _group_propagate(obj)
                else:
                    build_sheet(obj, context.scene.frame_current)
        return {"FINISHED"}


class ORIGA_OT_look_delete(bpy.types.Operator):
    bl_idname = "origa.look_delete"
    bl_label = "Delete Look"
    bl_description = "Remove this saved look"
    name: StringProperty()

    def execute(self, context):
        data = _load_looks()
        data.pop(self.name, None)
        _save_looks(data)
        return {"FINISHED"}


# --------------------------------------------------------------------------
# UI
# --------------------------------------------------------------------------
class ORIGA_PT_panel(bpy.types.Panel):
    bl_label = "Origa"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Origa"

    def draw(self, context):
        lay = self.layout
        wm = context.window_manager
        lay.row(align=True).prop(wm, "origa_ui", expand=True)
        obj = context.active_object
        row = lay.row(align=True)
        row.operator_menu_enum("origa.add_sheet", "preset", text="Add Sheet", icon="ADD")
        row.operator("origa.money_rain", icon="PARTICLES")
        if obj is None or obj.type != "MESH":
            return
        p = obj.origa
        if not p.is_paper:
            if p.bend_len > 0:
                b = lay.box()
                b.label(text="This Origa sheet is frozen", icon="FREEZE")
                b.operator("origa.make_editable", icon="FILE_REFRESH")
            else:
                lay.operator("origa.make_paper", icon="MESH_PLANE")
            return
        if p.is_member:
            g = p.group
            n = sum(1 for o in _group_objs(g) if o.origa.is_member)
            k = sum(1 for o in context.selected_objects if o.type == "MESH" and o.origa.is_member)
            b = lay.box()
            b.label(text=f"One of {n} copies: edits change all of them", icon="LINKED")
            r = b.row(align=True)
            r.operator("origa.group_select", icon="RESTRICT_SELECT_OFF")
            sub = r.row(align=True)
            sub.enabled = 0 < k < n
            sub.operator("origa.group_split", text=f"Separate Selected ({k})", icon="UNLINKED")
        if wm.origa_ui == "SIMPLE":
            _draw_picker(lay, context, p)
            return

        lay.operator_menu_enum("origa.apply_preset", "preset", text="Shape Preset", icon="PRESET")

        b = lay.box()
        b.label(text="Sheet", icon="FILE_BLANK")
        b.prop(p, "size_preset")
        r = b.row(align=True)
        r.prop(p, "length")
        r.prop(p, "width")
        b.prop(p, "keep_shape")
        b.prop(p, "thickness")
        r = b.row(align=True)
        r.prop(p, "bend_axis", expand=True)
        b.prop(p, "anchor")
        r = b.row(align=True)
        r.prop(p, "detail", text="")
        r.prop(p, "smooth_levels")
        if p.detail == "UNIFORM":
            r = b.row(align=True)
            r.prop(p, "res_bend")
            r.prop(p, "res_cross", text="Cross")
        else:
            b.prop(p, "cross_loops")
        b.label(text=f"{len(obj.data.vertices):,} vertices · {len(obj.data.polygons):,} faces",
                icon="MESH_DATA")
        b.operator("origa.load_texture", icon="IMAGE_DATA")
        r = b.row(align=True)
        r.prop(p, "uv_flip", toggle=True)
        r.prop(p, "uv_mirror", toggle=True)

        b = lay.box()
        b.label(text="Wave & Twist", icon="MOD_WAVE")
        b.prop(p, "wave_amount")
        r = b.row(align=True)
        r.prop(p, "wave_count")
        r.prop(p, "wave_phase")
        b.prop(p, "twist")
        b.prop(p, "cross_bend")

        b = lay.box()
        b.label(text="Folds", icon="MOD_SIMPLEDEFORM")
        b.prop(p, "fold_count")
        if p.fold_count:
            b.prop(p, "fold_angle")
            b.prop(p, "fold_style", text="")
            r = b.row(align=True)
            r.prop(p, "crease_softness")
            r.prop(p, "fold_offset")
            b.prop(p, "fold_flip")

        b = lay.box()
        b.label(text="Roll & Curl", icon="MOD_SCREW")
        b.prop(p, "roll_amount")
        if p.roll_amount > 0:
            r = b.row(align=True)
            r.prop(p, "roll_radius")
            r.prop(p, "roll_tightness")
            b.prop(p, "roll_from")
            r = b.row(align=True)
            r.prop(p, "roll_skew")
            r.prop(p, "roll_flare")
            r = b.row(align=True)
            sub = r.row(align=True)
            sub.enabled = p.roll_from == "BOTH"
            sub.prop(p, "roll_balance")
            b.prop(p, "roll_flip")
        b.prop(p, "edge_curl")
        if p.edge_curl:
            b.prop(p, "edge_curl_size")

        r = b.row(align=True)
        r.prop(p, "curl_start")
        r.prop(p, "curl_start_size")
        r = b.row(align=True)
        r.prop(p, "curl_end")
        r.prop(p, "curl_end_size")

        b = lay.box()
        b.label(text="Stand & Arches", icon="IPO_EASE_IN_OUT")
        b.prop(p, "lift_angle")
        if p.lift_angle:
            r = b.row(align=True)
            r.prop(p, "lift_at")
            r.prop(p, "lift_softness")
        b.prop(p, "arch_count")
        if p.arch_count:
            r = b.row(align=True)
            r.prop(p, "arch_height")
            r.prop(p, "arch_width")
            r = b.row(align=True)
            r.prop(p, "arch_decay")
            r.prop(p, "arch_lean")
            b.prop(p, "arch_start")
        if (p.lift_angle or p.arch_count) and p.anchor != "GROUND":
            b.label(text="Tip: set Anchor to Ground", icon="INFO")

        b = lay.box()
        b.label(text="Stack & Band", icon="DOCUMENTS")
        b.prop(p, "stack_count")
        if p.stack_count > 1:
            r = b.row(align=True)
            r.prop(p, "stack_gap")
            r.prop(p, "stack_jitter", text="Messy (0 = neat)")
            b.prop(p, "stack_flip")
            b.prop(p, "stack_fan")
        b.prop(p, "band")
        if p.band:
            b.row(align=True).prop(p, "band_direction", expand=True)
            r = b.row(align=True)
            r.prop(p, "band_count")
            r.prop(p, "band_position")
            r = b.row(align=True)
            r.prop(p, "band_width")
            r.prop(p, "band_thickness")
            if p.band_count > 1:
                b.prop(p, "band_spacing")
            b.prop(p, "band_style")
            b.row(align=True).prop(p, "band_shape", expand=True)
            r = b.row(align=True)
            r.prop(p, "band_wraps")
            r.prop(p, "band_twist")
            if p.band_wraps > 1:
                r = b.row(align=True)
                r.prop(p, "band_cross_len")
                r.prop(p, "band_cross_pos")
                b.prop(p, "band_turn_gap")
            b.prop(p, "band_wobble")

        b = lay.box()
        b.label(text="Torn Edges", icon="MOD_EDGESPLIT")
        b.prop(p, "tear_depth")
        if p.tear_depth:
            r = b.row(align=True)
            r.prop(p, "tear_detail")
            r.prop(p, "seed")

        b = lay.box()
        b.label(text="Wear & Edges", icon="BRUSH_DATA")
        b.prop(p, "wear")
        b.row(align=True).prop(p, "edges", expand=True)

        b = lay.box()
        b.label(text="Crumple", icon="FORCE_TURBULENCE")
        b.prop(p, "crumple")
        if p.crumple:
            r = b.row(align=True)
            r.prop(p, "crumple_scale")
            r.prop(p, "crumple_sharp", text="Sharp")
            b.prop(p, "seed")

        b = lay.box()
        b.label(text="Animation", icon="PLAY")
        b.prop(p, "flutter")
        if p.flutter:
            r = b.row(align=True)
            r.prop(p, "flutter_speed")
            r.prop(p, "twist_flutter")
        b.label(text="Tip: every slider can be keyframed (I key).", icon="INFO")
        if p.flutter or _has_origa_keys(obj):
            b.prop(context.scene.render, "use_lock_interface", text="Lock UI while rendering (needed)")
        _draw_anim(lay, context)

        lay.operator("origa.freeze", icon="FREEZE")


def _draw_picker(lay, context, p):
    wm = context.window_manager
    box = lay.box()
    box.row(align=True).prop(wm, "origa_cat", expand=True)
    row = box.row(align=True)
    c = row.column(align=True)
    c.scale_y = 7.0
    c.operator("origa.step_shape", text="", icon="TRIA_LEFT").step = -1
    row.template_icon_view(wm, "origa_shape", show_labels=False, scale=7.0, scale_popup=5.0)
    c = row.column(align=True)
    c.scale_y = 7.0
    c.operator("origa.step_shape", text="", icon="TRIA_RIGHT").step = 1
    r = box.row()
    r.alignment = "CENTER"
    r.label(text=PRESETS.get(p.preset_key, ("Custom",))[0])
    r = box.row(align=True)
    r.prop(p, "size_preset", text="")
    r.operator("origa.randomize", icon="FILE_REFRESH")


def _simple(context):
    return context.window_manager.origa_ui == "SIMPLE" and _active_paper(context) is not None


def _main_slider(p):
    if p.roll_amount > 0:
        return "roll_amount", "Roll"
    if p.fold_count > 0:
        return "fold_angle", "Fold"
    if p.arch_count > 0:
        return "arch_height", "Arches"
    if abs(p.lift_angle) > 0:
        return "lift_angle", "Lift"
    if abs(p.curl_end) > 0 or abs(p.edge_curl) > 0:
        return ("curl_end", "Curl") if abs(p.curl_end) > 0 else ("edge_curl", "Curl")
    if abs(p.wave_amount) > 0:
        return "wave_amount", "Wave"
    if p.crumple > 0:
        return "crumple", "Crumple"
    return None, None


class _SimpleSub:
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Origa"
    bl_parent_id = "ORIGA_PT_panel"

    @classmethod
    def poll(cls, context):
        return _simple(context)


class ORIGA_PT_s_look(_SimpleSub, bpy.types.Panel):
    bl_label = "Look"

    def draw(self, context):
        p = context.active_object.origa
        lay = self.layout
        k, label = _main_slider(p)
        if k:
            lay.prop(p, k, text=label)
        if p.stack_count > 1 or p.preset_key in ("STACK_ROLL", "STACK_FOLD", "BUNDLE", "FAN", "CARDS"):
            lay.prop(p, "stack_count")
            lay.prop(p, "stack_jitter", text="Messy")
            if p.stack_fan:
                lay.prop(p, "stack_fan")
        lay.prop(p, "wear")
        lay.label(text="Edges")
        lay.row(align=True).prop(p, "edges", expand=True)


class ORIGA_PT_s_band(_SimpleSub, bpy.types.Panel):
    bl_label = "Band"

    @classmethod
    def poll(cls, context):
        if not _simple(context):
            return False
        p = context.active_object.origa
        return p.stack_count > 1 or p.band

    def draw_header(self, context):
        self.layout.prop(context.active_object.origa, "band", text="")

    def draw(self, context):
        p = context.active_object.origa
        lay = self.layout
        lay.enabled = p.band
        g = lay.grid_flow(columns=2, even_columns=True, align=True)
        for key in ("SINGLE", "WOUND", "CROSSED", "CORD", "STRAP"):
            g.prop_enum(p, "band_style", key)
        lay.prop(p, "band_position")
        if p.band_style in ("WOUND", "CROSSED", "CORD"):
            lay.prop(p, "band_cross_pos", text="Turn Crossing")


class ORIGA_PT_s_many(_SimpleSub, bpy.types.Panel):
    bl_label = "Many at Once"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        wm = context.window_manager
        lay = self.layout
        lay.row(align=True).prop(wm, "origa_many", expand=True)
        if wm.origa_many in ("PILE", "FILL"):
            lay.prop(wm, "origa_pile_count")
            if wm.origa_many == "PILE":
                lay.prop(wm, "origa_pile_spread")
            lay.operator("origa.make_pile", text="Fill" if wm.origa_many == "FILL" else "Make Pile",
                         icon="PARTICLES")
        else:
            lay.prop(wm, "origa_pack_count")
            lay.operator("origa.pack", icon="MOD_ARRAY")


class ORIGA_PT_s_motion(_SimpleSub, bpy.types.Panel):
    bl_label = "Motion"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        p = context.active_object.origa
        lay = self.layout
        lay.prop(p, "flutter", text="Flutter", toggle=True)
        if p.flutter:
            lay.prop(p, "flutter_speed")
        r = lay.row(align=True)
        r.operator("origa.money_rain", text="Make It Rain", icon="PARTICLES")
        r.operator("origa.money_gun", icon="FORCE_WIND")
        _draw_anim(lay, context)


class ORIGA_PT_s_studio(_SimpleSub, bpy.types.Panel):
    bl_label = "Studio"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        wm = context.window_manager
        lay = self.layout
        lay.prop(wm, "origa_backdrop")
        lay.row(align=True).prop(wm, "origa_cam", expand=True)
        lay.operator("origa.add_studio", icon="LIGHT_AREA")


class ORIGA_PT_s_looks(_SimpleSub, bpy.types.Panel):
    bl_label = "My Looks"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        lay = self.layout
        looks = _load_looks()
        col = lay.column(align=True)
        for name in list(looks)[:12]:
            r = col.row(align=True)
            r.operator("origa.look_apply", text=name).name = name
            r.operator("origa.look_delete", text="", icon="X").name = name
        if not looks:
            lay.label(text="No saved looks yet")
        lay.operator("origa.look_save", icon="ADD")


class ORIGA_PT_links(bpy.types.Panel):
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Origa"
    bl_parent_id = "ORIGA_PT_panel"
    bl_label = "Links"
    bl_options = {"HIDE_HEADER"}

    def draw(self, context):
        r = self.layout.row(align=True)
        r.scale_y = 0.9
        r.operator("wm.url_open", text="What's New").url = "https://extensions.blender.org/add-ons/origa/"
        r.operator("wm.url_open", text="Tutorials").url = "https://github.com/iamkingsleey/Origa#how-it-works"
        r.operator("wm.url_open", text="Suggest").url = "https://github.com/iamkingsleey/Origa/issues/new"


def _convert_menu(self, context):
    self.layout.separator()
    self.layout.operator("origa.make_paper", text="Paper (Origa)", icon="FILE_BLANK")


def _add_menu(self, context):
    self.layout.operator_menu_enum("origa.add_sheet", "preset", text="Paper Sheet", icon="FILE_BLANK")


# --------------------------------------------------------------------------
# Live updates during playback (flutter + keyframed sliders)
# --------------------------------------------------------------------------
def _fcurves(action):
    """F-curves of an action on both legacy and slotted (4.4+/5.x) actions."""
    fcs = getattr(action, "fcurves", None)
    if fcs is not None:
        try:
            return list(fcs)
        except Exception:
            pass
    out = []
    for layer in getattr(action, "layers", ()):
        for strip in layer.strips:
            for bag in getattr(strip, "channelbags", ()):
                out.extend(bag.fcurves)
    return out


def _has_origa_keys(obj):
    ad = obj.animation_data
    if not ad or not ad.action:
        return False
    return any(fc.data_path.startswith("origa.") for fc in _fcurves(ad.action))


@persistent
def _frame_handler(scene, depsgraph=None):
    f = scene.frame_current
    for obj in scene.objects:
        p = obj.origa
        if not p.is_paper or p.is_member:
            continue
        keyed = _has_origa_keys(obj)
        if keyed:
            # read the keys ourselves: hidden pile sources are not animated by Blender
            vals = {}
            for fc in _fcurves(obj.animation_data.action):
                if fc.data_path.startswith("origa."):
                    k = fc.data_path[6:]
                    if hasattr(p, k) and not fc.mute:
                        v = fc.evaluate(f)
                        cur = getattr(p, k)
                        vals[k] = int(round(v)) if isinstance(cur, int) and not isinstance(cur, bool) else v
            if vals:
                _set_many(p, vals)
        if p.flutter or keyed:
            build_sheet(obj, f)


def _lock_for_render(scene):
    # Rebuilding meshes on frame change is only render-safe with a locked UI.
    if scene and not scene.render.use_lock_interface:
        scene.render.use_lock_interface = True


classes = (OrigaProps, ORIGA_OT_add, ORIGA_OT_preset, ORIGA_OT_make_paper,
           ORIGA_OT_texture, ORIGA_OT_rain, ORIGA_OT_freeze,
           ORIGA_OT_step_shape, ORIGA_OT_randomize, ORIGA_OT_group_select, ORIGA_OT_group_split, ORIGA_OT_make_editable, ORIGA_OT_pile, ORIGA_OT_pack, ORIGA_OT_money_gun, ORIGA_OT_animate, ORIGA_OT_anim_clear,
           ORIGA_OT_studio, ORIGA_OT_look_save, ORIGA_OT_look_apply, ORIGA_OT_look_delete,
           ORIGA_PT_panel, ORIGA_PT_s_look, ORIGA_PT_s_band, ORIGA_PT_s_many, ORIGA_PT_s_motion,
           ORIGA_PT_s_studio, ORIGA_PT_s_looks, ORIGA_PT_links)


_WM_PROPS = dict(
    origa_ui=EnumProperty(name="Mode", items=[("SIMPLE", "Simple", "The main controls"),
                                              ("FULL", "Full", "Every setting")], default="SIMPLE"),
    origa_cat=EnumProperty(name="Category", items=[(k, v[0], "") for k, v in CATEGORIES.items()],
                           default="MONEY"),
    origa_shape=EnumProperty(name="Shape", items=_shape_items, get=_shape_get, set=_shape_set),
    origa_many=EnumProperty(name="Many", items=[("PILE", "Pile", "A heap that settles with physics"),
                                                ("FILL", "Fill", "A dense, wall-to-wall heap"),
                                                ("PACK", "Packed", "Neat rows and layers")], default="PILE"),
    origa_anim=EnumProperty(name="Animation", items=ANIMS, default="ROLL_UP"),
    origa_anim_len=IntProperty(name="Frames", default=48, min=4, max=2000),
    origa_anim_ease=EnumProperty(name="Easing", items=EASES, default="SMOOTH"),
    origa_anim_loop=BoolProperty(name="Loop", default=False, description="Play forward and back, over and over"),
    origa_anim_stagger=IntProperty(name="Stagger", default=4, min=0, max=200,
                                   description="Frames between one sheet (or copy) starting and the next"),
    origa_pile_count=IntProperty(name="Count", default=40, min=2, max=500),
    origa_pile_spread=FloatProperty(name="Spread", default=0.5, min=0.05, max=3.0),
    origa_pack_count=IntProperty(name="Count", default=24, min=2, max=500),
    origa_backdrop=bpy.props.FloatVectorProperty(name="Backdrop", subtype="COLOR", size=3, min=0, max=1,
                                                 default=(0.85, 0.84, 0.82)),
    origa_cam=EnumProperty(name="Camera", items=[("TOP", "Top", "Looking straight down"),
                                                 ("HERO", "Hero", "Front, slightly above"),
                                                 ("CLOSE", "Close-up", "Tight, from the side")],
                           default="HERO"),
)


def _load_previews():
    global _PREVIEWS
    import os
    import bpy.utils.previews as _pv
    _PREVIEWS = _pv.new()
    folder = os.path.join(os.path.dirname(__file__), "thumbs")
    for key in PRESETS:
        path = os.path.join(folder, f"{key}.png")
        if os.path.exists(path):
            _PREVIEWS.load(key, path, "IMAGE")


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Object.origa = PointerProperty(type=OrigaProps)
    for k, prop in _WM_PROPS.items():
        setattr(bpy.types.WindowManager, k, prop)
    _load_previews()
    bpy.types.VIEW3D_MT_mesh_add.append(_add_menu)
    bpy.types.VIEW3D_MT_object_convert.append(_convert_menu)
    if _frame_handler not in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.append(_frame_handler)


def unregister():
    if _frame_handler in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.remove(_frame_handler)
    bpy.types.VIEW3D_MT_object_convert.remove(_convert_menu)
    bpy.types.VIEW3D_MT_mesh_add.remove(_add_menu)
    del bpy.types.Object.origa
    global _PREVIEWS
    for k in _WM_PROPS:
        delattr(bpy.types.WindowManager, k)
    if _PREVIEWS is not None:
        import bpy.utils.previews as _pv
        _pv.remove(_PREVIEWS)
        _PREVIEWS = None
    for c in reversed(classes):
        bpy.utils.unregister_class(c)


if __name__ == "__main__":
    register()
