"""Generic Starfield NavMesh (`NAVM` v17) & NavMesh Info Map (`NAVI` v17) compiler.

Supports:
1. Decoding & encoding Starfield `NVNM` (version 17, magic `0xA5E9A03C`) and `NVMI` subrecords
   byte-for-byte with verified exterior cell layout (`group_type=9`, `flags=0x40000`, trailing
   `0x000C, 0x0008`, 16-byte vertices, 21-byte triangles, 11-byte external connections (`<IIHB`:
   unk, target navm, target tri, target edge index) with edge bits `0x0100`/`0x0200`/`0x0400`,
   and spatial lookup grid).
2. Extracting authored `NAVM` geometry from placed `PKIN` records (`PKIN.CNAM -> storage CELL -> NAVM`)
   and transforming vertices into world space (automatically covering every vanilla hab module and
   the full 620-triangle landing pad deck/catwalk!).
3. Synthesizing clean walkable connector strips for airlocks, hallways, doorways, and extended stairs,
   welding coincident vertices, splitting T-junctions so connectors stitch seamlessly into hab floors,
   clipping triangles across Starfield's 100 m exterior cell grid, wiring cross-cell `external_connections`,
   and writing an additive `NAVI (0x00000FF1)` override so NPC companions navigate the entire site!
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import struct

from ...core.formids import FormKey
from ...core.loadorder import LoadOrder
from ...core.nodes import GroupNode, RecordNode
from ...core.subrecords import Subrecord
from ...scene.compile import cell_children_group
from ...scene.transform import Transform

SF = 'Starfield.esm'
NAVM_VERSION = 17
NAVM_MAGIC = 0xA5E9A03C
NAVI_KEY = FormKey(SF, 0x00000FF1)
FLT_MAX = 3.4028234663852886e+38
NAVM_FLAGS_EXTERIOR = 0x00040000

# External connection bit flags in triangle field `ext_flags` (offset +16 inside 21-byte triangle)
TRI_EDGE0_EXT = 0x0100
TRI_EDGE1_EXT = 0x0200
TRI_EDGE2_EXT = 0x0400


@dataclass
class NavTriangle:
    v0: int
    v1: int
    v2: int
    e0: int = 0xFFFF
    e1: int = 0xFFFF
    e2: int = 0xFFFF
    height: float = 3.0
    ext_flags: int = 0x0000
    tri_flags: int = 0x0018
    extra: int = 0x00


@dataclass
class NavMeshData:
    """Decoded Starfield `NVNM` v17 navmesh geometry."""
    vertices: list[tuple[float, float, float]] = field(default_factory=list)
    vertex_flags: list[int] = field(default_factory=list)
    triangles: list[NavTriangle] = field(default_factory=list)
    external_connections: list[tuple[int, int, int, int]] = field(default_factory=list)  # (unk, navm_raw, tri_idx, edge_idx)
    world_raw: int = 0
    cell_or_grid: int = 0
    is_exterior: bool = True


def pack_cell_grid(gx: int, gy: int) -> int:
    """Pack exterior cell `(gx, gy)` into Starfield's `NVNM`/`NVMI` `(i16 gy, i16 gx)` u32."""
    return struct.unpack('<I', struct.pack('<hh', int(gy), int(gx)))[0]


def parse_nvnm(data: bytes) -> NavMeshData:
    """Parse vertices and triangles from a Starfield v17 `NVNM` subrecord."""
    if len(data) < 24:
        raise ValueError(f'NVNM too short ({len(data)} bytes)')
    ver, magic, wrld, cell_or_grid = struct.unpack_from('<4I', data, 0)
    if ver != NAVM_VERSION or magic != NAVM_MAGIC:
        raise ValueError(f'Unsupported NVNM header ver={ver} magic=0x{magic:08X}')
    off = 16
    n_verts, = struct.unpack_from('<I', data, off)
    off += 4
    verts: list[tuple[float, float, float]] = []
    vflags: list[int] = []
    for _ in range(n_verts):
        x, y, z, vf = struct.unpack_from('<3fI', data, off)
        off += 16
        verts.append((x, y, z))
        vflags.append(vf)
    n_tris, = struct.unpack_from('<I', data, off)
    off += 4
    tris: list[NavTriangle] = []
    for _ in range(n_tris):
        v0, v1, v2, e0, e1, e2, h, ef, tf, ex = struct.unpack_from('<6HfHHB', data, off)
        off += 21
        tris.append(NavTriangle(v0, v1, v2, e0, e1, e2, h, ef, tf, ex))
    exts: list[tuple[int, int, int, int]] = []
    if off + 4 <= len(data):
        n_ext, = struct.unpack_from('<I', data, off)
        off += 4
        if off + n_ext * 11 <= len(data):
            for _ in range(n_ext):
                u, nfid, tid, eidx = struct.unpack_from('<IIHB', data, off)
                off += 11
                exts.append((u, nfid, tid, eidx))
    return NavMeshData(
        vertices=verts,
        vertex_flags=vflags,
        triangles=tris,
        external_connections=exts,
        world_raw=wrld,
        cell_or_grid=cell_or_grid,
        is_exterior=(wrld != 0),
    )


def encode_nvnm(mesh: NavMeshData) -> bytes:
    """Serialize a `NavMeshData` into a valid Starfield v17 `NVNM` subrecord with spatial lookup grid."""
    out = bytearray()
    out += struct.pack('<4I', NAVM_VERSION, NAVM_MAGIC, mesh.world_raw, mesh.cell_or_grid)
    out += struct.pack('<I', len(mesh.vertices))
    default_vf = 1 if mesh.is_exterior else 0
    for i, (x, y, z) in enumerate(mesh.vertices):
        vf = mesh.vertex_flags[i] if i < len(mesh.vertex_flags) else default_vf
        out += struct.pack('<3fI', float(x), float(y), float(z), vf)
    out += struct.pack('<I', len(mesh.triangles))
    for t in mesh.triangles:
        out += struct.pack(
            '<6HfHHB',
            t.v0, t.v1, t.v2, t.e0, t.e1, t.e2,
            float(t.height), t.ext_flags, t.tri_flags, t.extra,
        )
    # External connections (11 bytes each: u32 unk, u32 target_navm, u16 target_tri, u8 target_edge_idx)
    out += struct.pack('<I', len(mesh.external_connections))
    for unk, nfid, tid, eidx in mesh.external_connections:
        out += struct.pack('<IIHB', unk, nfid, tid, eidx)
    # 4 empty tables: door triangles, cover edges, cover triangle indices, portal links
    out += struct.pack('<4I', 0, 0, 0, 0)

    # Spatial acceleration grid (verified byte-exact against Starfield Apollo & sfta05 exterior NAVMs)
    if mesh.vertices:
        xs = [v[0] for v in mesh.vertices]
        ys = [v[1] for v in mesh.vertices]
        zs = [v[2] for v in mesh.vertices]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        min_z = min(zs)
        max_z = max(
            (max(mesh.vertices[t.v0][2], mesh.vertices[t.v1][2], mesh.vertices[t.v2][2]) + min(t.height, 4.0)
             if t.height < 1e20 else FLT_MAX)
            for t in mesh.triangles
        ) if mesh.triangles else max(zs)
    else:
        min_x = max_x = min_y = max_y = min_z = max_z = 0.0

    span_x = max(max_x - min_x, 0.01)
    span_y = max(max_y - min_y, 0.01)
    divisor = max(1, min(12, int(math.ceil(max(span_x, span_y) / 12.0))))
    cell_dx = span_x / divisor
    cell_dy = span_y / divisor
    buckets: list[list[int]] = [[] for _ in range(divisor * divisor)]
    for ti, t in enumerate(mesh.triangles):
        p0, p1, p2 = mesh.vertices[t.v0], mesh.vertices[t.v1], mesh.vertices[t.v2]
        tx0, tx1 = min(p0[0], p1[0], p2[0]), max(p0[0], p1[0], p2[0])
        ty0, ty1 = min(p0[1], p1[1], p2[1]), max(p0[1], p1[1], p2[1])
        ix0 = max(0, min(divisor - 1, int(math.floor((tx0 - min_x) / cell_dx))))
        ix1 = max(0, min(divisor - 1, int(math.floor((tx1 - min_x) / cell_dx))))
        iy0 = max(0, min(divisor - 1, int(math.floor((ty0 - min_y) / cell_dy))))
        iy1 = max(0, min(divisor - 1, int(math.floor((ty1 - min_y) / cell_dy))))
        for iy in range(iy0, iy1 + 1):
            row = iy * divisor
            for ix in range(ix0, ix1 + 1):
                buckets[row + ix].append(ti)

    out += struct.pack('<I2f3f3f', divisor, cell_dx, cell_dy, min_x, min_y, min_z, max_x, max_y, max_z)
    for b in buckets:
        out += struct.pack('<I', len(b))
        for ti in b:
            out += struct.pack('<H', ti)

    # Exterior NAVMs end with (u16=12, u16=8); interior NAVMs end with (0, 0)
    if mesh.is_exterior:
        out += struct.pack('<HH', 12, 8)
    else:
        out += struct.pack('<HH', 0, 0)
    return bytes(out)


def encode_nvmi(
    navm_raw: int,
    center: tuple[float, float, float],
    world_raw: int,
    cell_or_grid: int,
    *,
    merged_navms: list[int] | tuple[int, ...] = (),
    flags: int = 0x00000000,
) -> bytes:
    """Serialize one Starfield v17 `NVMI` entry for `NAVI (0x00000FF1)` (58B + 4B * len(merged_navms))."""
    out = bytearray()
    out += struct.pack('<II3ff', navm_raw, flags, float(center[0]), float(center[1]), float(center[2]), 0.0)
    out += struct.pack('<I', len(merged_navms))
    for m in merged_navms:
        out += struct.pack('<I', m)
    # preferred_count=0, door_count=0, cover_portal_count=0, has_island_data=0
    out += struct.pack('<3IB', 0, 0, 0, 0)
    # Tail: magic, parent_world, cell_or_grid, cell_unk=0, end_u8=0
    out += struct.pack('<4IB', NAVM_MAGIC, world_raw, cell_or_grid, 0, 0)
    return bytes(out)


# -- authored PKIN NAVM extraction ----------------------------------------------------------------

def extract_pkin_navmesh(load_order: LoadOrder, pkin_key: FormKey) -> NavMeshData | None:
    """Read the authored `NAVM` inside a `PKIN`'s storage `CELL` (`PKIN.CNAM`), if any."""
    src = load_order.plugin(pkin_key.plugin)
    if src is None:
        return None
    pkin = src.find(src.codec.encode(pkin_key))
    if pkin is None or pkin.signature != 'PKIN':
        return None
    cnam = pkin.get('CNAM')
    if cnam is None or len(cnam.data) < 4:
        return None
    cell = src.find(int.from_bytes(cnam.data[:4], 'little'))
    if cell is None or cell.signature != 'CELL' or cell.parent is None:
        return None
    pos = cell.parent.children.index(cell)
    grp = cell.parent.children[pos + 1] if pos + 1 < len(cell.parent.children) else None
    if not isinstance(grp, GroupNode):
        return None
    for sub in grp.groups():
        for ch in sub.children:
            if getattr(ch, 'signature', None) == 'NAVM':
                nvnm = ch.get('NVNM')
                if nvnm is not None and len(nvnm.data) >= 24:
                    try:
                        return parse_nvnm(bytes(nvnm.data))
                    except ValueError:
                        return None
    return None


# -- geometry helpers: quad strips, T-junction stitching, cell clipping, adjacency ----------------

def _cross2d(a: tuple[float, float, float], b: tuple[float, float, float], c: tuple[float, float, float]) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def make_quad_strip_triangles(
    world_tr: Transform,
    x0: float, x1: float,
    y0: float, y1: float,
    z0: float, z1: float | None = None,
    *,
    step: float = 1.6,
    height: float = 2.6,
    slope_axis: str = 'x',
) -> list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], float]]:
    """Build a subdivided CCW grid of walkable triangles in `world_tr` local space.
    When `z1` is given, linearly interpolates Z from `z0` to `z1` along `slope_axis` ('x' or 'y').
    """
    if z1 is None:
        z1 = z0
    nx = max(1, int(math.ceil(abs(x1 - x0) / step)))
    ny = max(1, int(math.ceil(abs(y1 - y0) / step)))
    grid: list[list[tuple[float, float, float]]] = []
    for iy in range(ny + 1):
        ty = iy / ny
        ly = y0 + (y1 - y0) * ty
        row: list[tuple[float, float, float]] = []
        for ix in range(nx + 1):
            tx = ix / nx
            lx = x0 + (x1 - x0) * tx
            lz = z0 + (z1 - z0) * (tx if slope_axis == 'x' else ty)
            row.append(world_tr.apply((lx, ly, lz)))
        grid.append(row)

    out = []
    for iy in range(ny):
        for ix in range(nx):
            p00 = grid[iy][ix]
            p10 = grid[iy][ix + 1]
            p11 = grid[iy + 1][ix + 1]
            p01 = grid[iy + 1][ix]
            for a, b, c in ((p00, p10, p11), (p00, p11, p01)):
                area2 = _cross2d(a, b, c)
                if abs(area2) < 1e-4:
                    continue
                if area2 < 0.0:
                    b, c = c, b
                out.append((a, b, c, height))
    return out


def _clip_poly_plane(
    poly: list[tuple[float, float, float]],
    axis: int,
    val: float,
    keep_ge: bool,
) -> list[tuple[float, float, float]]:
    """Sutherland-Hodgman clip of a 3D polygon against `p[axis] >= val` (or `<= val`)."""
    if not poly:
        return []
    eps = 1e-6

    def inside(p):
        return p[axis] >= val - eps if keep_ge else p[axis] <= val + eps

    def intersect(a, b):
        da = a[axis] - val
        db = b[axis] - val
        denom = da - db
        t = 0.5 if abs(denom) < 1e-12 else da / denom
        t = max(0.0, min(1.0, t))
        res = [
            a[0] + (b[0] - a[0]) * t,
            a[1] + (b[1] - a[1]) * t,
            a[2] + (b[2] - a[2]) * t,
        ]
        res[axis] = val  # exact bit-identical coordinate on the cell plane!
        return (res[0], res[1], res[2])

    out: list[tuple[float, float, float]] = []
    prev = poly[-1]
    prev_in = inside(prev)
    for cur in poly:
        cur_in = inside(cur)
        if cur_in:
            if not prev_in:
                out.append(intersect(prev, cur))
            out.append(cur)
        elif prev_in:
            out.append(intersect(prev, cur))
        prev, prev_in = cur, cur_in
    return out


def _clip_triangle_to_cells(
    a: tuple[float, float, float],
    b: tuple[float, float, float],
    c: tuple[float, float, float],
    height: float,
) -> list[tuple[tuple[int, int], tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], float]]:
    """Clip a triangle along Starfield's 100 m exterior cell grid lines so every resulting
    sub-triangle lies 100% inside a single cell `(gx, gy)` with exact matching boundary vertices."""
    gx0 = math.floor(min(a[0], b[0], c[0]) / 100.0)
    gx1 = math.floor((max(a[0], b[0], c[0]) - 1e-5) / 100.0)
    gy0 = math.floor(min(a[1], b[1], c[1]) / 100.0)
    gy1 = math.floor((max(a[1], b[1], c[1]) - 1e-5) / 100.0)
    if gx0 == gx1 and gy0 == gy1:
        return [((gx0, gy0), a, b, c, height)]

    out = []
    for gx in range(gx0, gx1 + 1):
        x_lo, x_hi = gx * 100.0, (gx + 1) * 100.0
        px = _clip_poly_plane([a, b, c], 0, x_lo, True)
        px = _clip_poly_plane(px, 0, x_hi, False)
        if len(px) < 3:
            continue
        for gy in range(gy0, gy1 + 1):
            y_lo, y_hi = gy * 100.0, (gy + 1) * 100.0
            py = _clip_poly_plane(px, 1, y_lo, True)
            py = _clip_poly_plane(py, 1, y_hi, False)
            if len(py) < 3:
                continue
            p0 = py[0]
            for i in range(1, len(py) - 1):
                pa, pb, pc = p0, py[i], py[i + 1]
                area2 = _cross2d(pa, pb, pc)
                if abs(area2) < 1e-4:
                    continue
                if area2 < 0.0:
                    pb, pc = pc, pb
                out.append(((gx, gy), pa, pb, pc, height))
    return out


def _weld_and_stitch_soup(
    raw_tris: list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], float]],
    *,
    weld_xy: float = 0.14,
    weld_z: float = 0.28,
    t_junction_tol: float = 0.22,
) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int, float]]]:
    """Weld nearby vertices and split T-junction boundary edges so hab floors and connector strips
    share exact topological edges."""
    verts: list[tuple[float, float, float]] = []
    # Spatial hash cell size = 0.5 m
    inv_cell = 2.0
    buckets: dict[tuple[int, int], list[int]] = {}

    def get_vert(p: tuple[float, float, float]) -> int:
        bx, by = int(math.floor(p[0] * inv_cell)), int(math.floor(p[1] * inv_cell))
        best_idx = -1
        best_d2 = weld_xy * weld_xy
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for vi in buckets.get((bx + dx, by + dy), ()):
                    q = verts[vi]
                    if abs(p[2] - q[2]) > weld_z:
                        continue
                    d2 = (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2
                    if d2 <= best_d2:
                        best_d2 = d2
                        best_idx = vi
        if best_idx >= 0:
            return best_idx
        vi = len(verts)
        verts.append(p)
        buckets.setdefault((bx, by), []).append(vi)
        return vi

    tris: list[tuple[int, int, int, float]] = []
    for a, b, c, h in raw_tris:
        i0, i1, i2 = get_vert(a), get_vert(b), get_vert(c)
        if i0 == i1 or i1 == i2 or i2 == i0:
            continue
        area2 = _cross2d(verts[i0], verts[i1], verts[i2])
        if abs(area2) < 1e-4:
            continue
        if area2 < 0.0:
            i1, i2 = i2, i1
        tris.append((i0, i1, i2, h))

    # T-junction stitching (2 passes): split any triangle whose boundary edge passes close to another vertex
    for _pass in range(2):
        # Count directed edges to find open boundary edges (unmatched opposite edge)
        dir_edges: set[tuple[int, int]] = set()
        for i0, i1, i2, _ in tris:
            dir_edges.add((i0, i1))
            dir_edges.add((i1, i2))
            dir_edges.add((i2, i0))

        new_tris: list[tuple[int, int, int, float]] = []
        splits = 0
        for i0, i1, i2, h in tris:
            split_done = False
            tri_vs = (i0, i1, i2)
            for ei in range(3):
                u = tri_vs[ei]
                v = tri_vs[(ei + 1) % 3]
                w = tri_vs[(ei + 2) % 3]
                if (v, u) in dir_edges:
                    continue  # already stitched!
                pu, pv = verts[u], verts[v]
                ex, ey, ez = pv[0] - pu[0], pv[1] - pu[1], pv[2] - pu[2]
                elen2 = ex * ex + ey * ey
                if elen2 < 0.09:
                    continue
                # Search spatial buckets along edge AABB
                bx0 = int(math.floor((min(pu[0], pv[0]) - t_junction_tol) * inv_cell))
                bx1 = int(math.floor((max(pu[0], pv[0]) + t_junction_tol) * inv_cell))
                by0 = int(math.floor((min(pu[1], pv[1]) - t_junction_tol) * inv_cell))
                by1 = int(math.floor((max(pu[1], pv[1]) + t_junction_tol) * inv_cell))
                best_p = -1
                best_d = t_junction_tol
                for bx in range(bx0, bx1 + 1):
                    for by in range(by0, by1 + 1):
                        for pi in buckets.get((bx, by), ()):
                            if pi in (u, v, w):
                                continue
                            pp = verts[pi]
                            t = ((pp[0] - pu[0]) * ex + (pp[1] - pu[1]) * ey) / elen2
                            if not (0.04 < t < 0.96):
                                continue
                            proj_z = pu[2] + ez * t
                            if abs(pp[2] - proj_z) > weld_z:
                                continue
                            proj_x = pu[0] + ex * t
                            proj_y = pu[1] + ey * t
                            d = math.hypot(pp[0] - proj_x, pp[1] - proj_y)
                            if d < best_d:
                                best_d = d
                                best_p = pi
                if best_p >= 0:
                    # Split triangle (u, v, w) into (u, best_p, w) and (best_p, v, w)
                    for ta, tb, tc in ((u, best_p, w), (best_p, v, w)):
                        a2 = _cross2d(verts[ta], verts[tb], verts[tc])
                        if abs(a2) >= 1e-4:
                            if a2 < 0.0:
                                tb, tc = tc, tb
                            new_tris.append((ta, tb, tc, h))
                    split_done = True
                    splits += 1
                    break
            if not split_done:
                new_tris.append((i0, i1, i2, h))
        tris = new_tris
        if splits == 0:
            break

    # Step 3: Stitch nearby disconnected components (e.g. hab floors <-> doorway/walkway/airlock strips)
    # by bridging facing open boundary edges with exact vertex-sharing CCW quads!
    tris = _stitch_nearby_components(verts, tris)
    return verts, tris


def _stitch_nearby_components(
    verts: list[tuple[float, float, float]],
    tris: list[tuple[int, int, int, float]],
    *,
    max_gap_xy: float = 2.4,
    max_gap_z: float = 0.45,
) -> list[tuple[int, int, int, float]]:
    """Connect separate navmesh islands whose open boundary edges face/approach each other across
    a doorway, walkway, or airlock threshold by emitting exact vertex-sharing bridge triangles."""
    if not tris:
        return tris

    # Build triangle adjacency via shared undirected edges
    edge_tris: dict[tuple[int, int], list[int]] = {}
    dir_edges: set[tuple[int, int]] = set()
    for ti, (i0, i1, i2, _) in enumerate(tris):
        for u, v in ((i0, i1), (i1, i2), (i2, i0)):
            dir_edges.add((u, v))
            edge_tris.setdefault((u, v) if u < v else (v, u), []).append(ti)

    parent = list(range(len(tris)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for tlist in edge_tris.values():
        if len(tlist) >= 2:
            t0 = tlist[0]
            for t_other in tlist[1:]:
                union(t0, t_other)

    # Collect open boundary edges: (u, v, tri_h, comp_root, mx, my, mz, ux, uy, length)
    open_edges: list[tuple[int, int, float, int, float, float, float, float, float, float]] = []
    for ti, (i0, i1, i2, h) in enumerate(tris):
        root = find(ti)
        for u, v in ((i0, i1), (i1, i2), (i2, i0)):
            if (v, u) in dir_edges:
                continue
            pu, pv = verts[u], verts[v]
            dx, dy = pv[0] - pu[0], pv[1] - pu[1]
            elen = math.hypot(dx, dy)
            if elen < 0.25:
                continue
            open_edges.append((
                u, v, h, root,
                0.5 * (pu[0] + pv[0]), 0.5 * (pu[1] + pv[1]), 0.5 * (pu[2] + pv[2]),
                dx / elen, dy / elen, elen,
            ))

    # Candidate bridge pairs between DIFFERENT components, sorted by midpoint distance
    cands: list[tuple[float, int, int]] = []
    n_oe = len(open_edges)
    for i in range(n_oe):
        _, _, _, r1, mx1, my1, mz1, ux1, uy1, _ = open_edges[i]
        for j in range(i + 1, n_oe):
            _, _, _, r2, mx2, my2, mz2, ux2, uy2, _ = open_edges[j]
            if r1 == r2:
                continue
            if abs(mz1 - mz2) > max_gap_z:
                continue
            dist = math.hypot(mx1 - mx2, my1 - my2)
            if dist > max_gap_xy:
                continue
            # Prefer anti-parallel facing edges; allow any close overlapping/threshold edge within 1.4 m
            dot = ux1 * ux2 + uy1 * uy2
            if dot > -0.25 and dist > 1.4:
                continue
            score = dist + max(0.0, dot + 0.5) * 0.6
            cands.append((score, i, j))

    cands.sort(key=lambda item: item[0])
    used_edges: set[int] = set()
    pair_bridges: dict[tuple[int, int], int] = {}
    added: list[tuple[int, int, int, float]] = []

    for _, i, j in cands:
        if i in used_edges or j in used_edges:
            continue
        u1, v1, h1, r1, *_ = open_edges[i]
        u2, v2, h2, r2, *_ = open_edges[j]
        # Allow merging distinct components, PLUS up to 1 extra loop bridge between already-adjacent pairs
        ra, rb = find(r1), find(r2)
        orig_pair = (r1, r2) if r1 < r2 else (r2, r1)
        if ra == rb and pair_bridges.get(orig_pair, 0) >= 1:
            continue
        # Ensure all 4 vertices are distinct (or handle 1 shared vertex as a single bridge triangle)
        h_mid = min(h1, h2)
        if len({u1, v1, u2, v2}) == 3:
            pts_set = [v for v in (u1, v1, u2, v2)]
            uniq = list(dict.fromkeys(pts_set))
            a, b, c = uniq[0], uniq[1], uniq[2]
            area2 = _cross2d(verts[a], verts[b], verts[c])
            if abs(area2) >= 1e-4:
                if area2 < 0.0:
                    b, c = c, b
                added.append((a, b, c, h_mid))
                used_edges.add(i)
                used_edges.add(j)
                union(r1, r2)
                pair_bridges[orig_pair] = pair_bridges.get(orig_pair, 0) + 1
            continue
        if len({u1, v1, u2, v2}) < 4:
            continue
        # Check outward-facing winding: (v1->u1) is opposite of edge i (u1->v1), (v2->u2) is opposite of edge j (u2->v2).
        # Both bridge triangles MUST have positive CCW area2 > 1e-4 without flipping, so they share exact
        # opposite directed edges with BOTH components and never create disconnected overlapping slivers!
        pu1, pv1, pu2, pv2 = verts[u1], verts[v1], verts[u2], verts[v2]
        # Verify each edge sits on the outside (right-hand side) of the other edge!
        # Right-hand normal of (u1->v1) is (dy1, -dx1); midpoint of e2 must be on right side (or nearly collinear)
        nx1, ny1 = (pv1[1] - pu1[1]), -(pv1[0] - pu1[0])
        nx2, ny2 = (pv2[1] - pu2[1]), -(pv2[0] - pu2[0])
        m1x, m1y = 0.5 * (pu1[0] + pv1[0]), 0.5 * (pu1[1] + pv1[1])
        m2x, m2y = 0.5 * (pu2[0] + pv2[0]), 0.5 * (pu2[1] + pv2[1])
        if (m2x - m1x) * nx1 + (m2y - m1y) * ny1 < -0.05:
            continue
        if (m1x - m2x) * nx2 + (m1y - m2y) * ny2 < -0.05:
            continue

        # Try both diagonal splits of the CCW quad (v1, u1, v2, u2):
        # Split A: (v1, u1, v2) + (v1, v2, u2) -> uses edges (v1,u1) and (v2,u2)
        # Split B: (v1, u1, u2) + (u1, v2, u2) -> uses edges (v1,u1) and (v2,u2)
        split_a = ((v1, u1, v2), (v1, v2, u2))
        split_b = ((v1, u1, u2), (u1, v2, u2))
        chosen = None
        for cand_tris in (split_a, split_b):
            if all(_cross2d(verts[ta], verts[tb], verts[tc]) > 1e-4 for ta, tb, tc in cand_tris):
                chosen = cand_tris
                break
        if chosen is not None:
            for ta, tb, tc in chosen:
                added.append((ta, tb, tc, h_mid))
            used_edges.add(i)
            used_edges.add(j)
            union(r1, r2)
            pair_bridges[orig_pair] = pair_bridges.get(orig_pair, 0) + 1

    return list(tris) + added


# -- high-level worldspace navmesh builder --------------------------------------------------------

def _quant_pos(p: tuple[float, float, float]) -> tuple[int, int, int]:
    return (round(p[0] * 200), round(p[1] * 200), round(p[2] * 200))


@dataclass
class NavObstacle:
    """Oriented 3D bounding box of a floor-standing furniture/fixture obstacle to carve out of hab navmeshes."""
    transform: Transform
    min_x: float
    max_x: float
    min_y: float
    max_y: float
    min_z: float
    max_z: float
    _inv: Transform | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self._inv = self.transform.inverse()

    def contains_world(self, p: tuple[float, float, float], *, margin: float = 0.04) -> bool:
        lp = self._inv.apply(p)
        if not (self.min_x + margin <= lp[0] <= self.max_x - margin):
            return False
        if not (self.min_y + margin <= lp[1] <= self.max_y - margin):
            return False
        return (self.min_z - 0.55) <= lp[2] <= (self.max_z + 0.35)


def _carve_obstacles(
    tris: list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], float]],
    obstacles: list[NavObstacle] | tuple[NavObstacle, ...],
) -> tuple[list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], float]], int]:
    """Subdivide hab floor triangles near placed furniture OBBs and remove triangles inside solid obstacles."""
    if not obstacles or not tris:
        return tris, 0

    # Precompute loose world-space AABB for each obstacle for fast culling
    obs_aabbs: list[tuple[float, float, float, float, float, float, NavObstacle]] = []
    for ob in obstacles:
        corners = [
            ob.transform.apply((cx, cy, cz))
            for cx in (ob.min_x, ob.max_x)
            for cy in (ob.min_y, ob.max_y)
            for cz in (ob.min_z, ob.max_z)
        ]
        xs = [c[0] for c in corners]
        ys = [c[1] for c in corners]
        zs = [c[2] for c in corners]
        obs_aabbs.append((min(xs) - 0.2, max(xs) + 0.2, min(ys) - 0.2, max(ys) + 0.2, min(zs) - 0.6, max(zs) + 0.4, ob))

    def _mid(u: tuple[float, float, float], v: tuple[float, float, float]) -> tuple[float, float, float]:
        return (0.5 * (u[0] + v[0]), 0.5 * (u[1] + v[1]), 0.5 * (u[2] + v[2]))

    def _overlapping(a, b, c) -> list[NavObstacle]:
        tx0, tx1 = min(a[0], b[0], c[0]), max(a[0], b[0], c[0])
        ty0, ty1 = min(a[1], b[1], c[1]), max(a[1], b[1], c[1])
        tz0, tz1 = min(a[2], b[2], c[2]), max(a[2], b[2], c[2])
        hits = []
        for ox0, ox1, oy0, oy1, oz0, oz1, ob in obs_aabbs:
            if tx1 < ox0 or tx0 > ox1 or ty1 < oy0 or ty0 > oy1 or tz1 < oz0 or tz0 > oz1:
                continue
            hits.append(ob)
        return hits

    # Subdivide any triangle overlapping an obstacle up to 2 levels (until max edge <= 0.75 m)
    cur = list(tris)
    for _lvl in range(2):
        nxt = []
        for a, b, c, h in cur:
            hits = _overlapping(a, b, c)
            if not hits:
                nxt.append((a, b, c, h))
                continue
            max_e = max(
                math.hypot(b[0] - a[0], b[1] - a[1]),
                math.hypot(c[0] - b[0], c[1] - b[1]),
                math.hypot(a[0] - c[0], a[1] - c[1]),
            )
            if max_e <= 0.75:
                nxt.append((a, b, c, h))
                continue
            mab, mbc, mca = _mid(a, b), _mid(b, c), _mid(c, a)
            for ta, tb, tc in ((a, mab, mca), (mab, b, mbc), (mca, mbc, c), (mab, mbc, mca)):
                nxt.append((ta, tb, tc, h))
        cur = nxt

    kept = []
    carved = 0
    for a, b, c, h in cur:
        hits = _overlapping(a, b, c)
        if not hits:
            kept.append((a, b, c, h))
            continue
        cent = ((a[0] + b[0] + c[0]) / 3.0, (a[1] + b[1] + c[1]) / 3.0, (a[2] + b[2] + c[2]) / 3.0)
        if any(ob.contains_world(cent) for ob in hits):
            carved += 1
            continue
        kept.append((a, b, c, h))
    return kept, carved


def build_worldspace_navmeshes(
    tx,
    load_order: LoadOrder,
    overlay,
    placed_packins: list[tuple[FormKey, Transform]],
    *,
    extra_triangles: list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], float]] = (),
    obstacles: list[NavObstacle] | tuple[NavObstacle, ...] = (),
    weld_xy: float = 0.14,
    weld_z: float = 0.28,
    emit_navi: bool = False,
) -> dict:
    """Build stitched per-cell exterior `NAVM` records for an overlay worldspace from authored
    `PKIN` navmeshes + optional bridge/stair/ground triangles, carving out placed furniture OBBs.

    Note: `emit_navi` defaults to `False` because Starfield's engine loads per-cell `NAVM`s and
    their 11-byte cross-cell links natively across loaded cells, whereas overriding global
    `NAVI (0x00000FF1)` can interfere with planet map markers / fast-travel loading.
    """
    plugin = tx.plugin
    pkin_raw_tris: list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], float]] = []

    pkin_cache: dict[FormKey, NavMeshData | None] = {}
    pkin_used = 0
    pkin_tris = 0
    for base_key, tr in placed_packins:
        if base_key not in pkin_cache:
            pkin_cache[base_key] = extract_pkin_navmesh(load_order, base_key)
        nm = pkin_cache[base_key]
        if nm is None or not nm.triangles:
            continue
        pkin_used += 1
        wvs = [tr.apply(v) for v in nm.vertices]
        for t in nm.triangles:
            a, b, c = wvs[t.v0], wvs[t.v1], wvs[t.v2]
            area2 = _cross2d(a, b, c)
            if abs(area2) < 1e-4:
                continue
            if area2 < 0.0:
                b, c = c, b
            h = t.height if (0.5 <= t.height < 1e20) else FLT_MAX
            pkin_raw_tris.append((a, b, c, h))
            pkin_tris += 1

    # Carve placed furniture obstacles out of hab PKIN floor triangles (leaving doorway/stair bridges intact!)
    carved_tris = 0
    if obstacles and pkin_raw_tris:
        pkin_raw_tris, carved_tris = _carve_obstacles(pkin_raw_tris, obstacles)

    raw_tris = pkin_raw_tris + list(extra_triangles)
    if not raw_tris:
        return {'navms_created': 0, 'triangles': 0, 'external_links': 0, 'obstacles_carved': 0}

    # 1. Weld coincident vertices & stitch T-junctions globally across all rooms/bridges
    stitched_verts, stitched_tris = _weld_and_stitch_soup(raw_tris, weld_xy=weld_xy, weld_z=weld_z)

    # 2. Clip triangles cleanly to Starfield's 100 m exterior cell grid
    cell_raw_tris: dict[tuple[int, int], list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], float]]] = {}
    for i0, i1, i2, h in stitched_tris:
        for grid, a, b, c, ch in _clip_triangle_to_cells(stitched_verts[i0], stitched_verts[i1], stitched_verts[i2], h):
            if grid in overlay.cells:
                cell_raw_tris.setdefault(grid, []).append((a, b, c, ch))

    if not cell_raw_tris:
        return {'navms_created': 0, 'triangles': 0, 'external_links': 0}

    # 3. Build per-cell vertex/triangle arrays and allocate a NAVM FormKey per occupied cell
    world_raw = plugin.codec.encode(overlay.world.form_key)
    cell_meshes: dict[tuple[int, int], tuple[FormKey, int, NavMeshData]] = {}
    # Global directed edge lookup: (quant(p_u), quant(p_v)) -> (grid, tri_idx, edge_idx)
    edge_map: dict[tuple[tuple[int, int, int], tuple[int, int, int]], list[tuple[tuple[int, int], int, int]]] = {}

    for grid in sorted(cell_raw_tris.keys()):
        ctris = cell_raw_tris[grid]
        v_map: dict[tuple[int, int, int], int] = {}
        cverts: list[tuple[float, float, float]] = []
        nav_tris: list[NavTriangle] = []

        def _cv(p: tuple[float, float, float]) -> int:
            q = _quant_pos(p)
            idx = v_map.get(q)
            if idx is None:
                idx = len(cverts)
                v_map[q] = idx
                cverts.append(p)
            return idx

        seen_tri_sets: set[frozenset[int]] = set()
        for a, b, c, h in ctris:
            v0, v1, v2 = _cv(a), _cv(b), _cv(c)
            if v0 == v1 or v1 == v2 or v2 == v0:
                continue
            tri_key = frozenset((v0, v1, v2))
            if tri_key in seen_tri_sets:
                continue
            seen_tri_sets.add(tri_key)
            area2 = _cross2d(cverts[v0], cverts[v1], cverts[v2])
            if abs(area2) < 1e-4:
                continue
            if area2 < 0.0:
                v1, v2 = v2, v1
            ti = len(nav_tris)
            nav_tris.append(NavTriangle(
                v0, v1, v2,
                height=h,
                ext_flags=0x0000,
                tri_flags=0x0018,
                extra=0x00,
            ))
            pts = (cverts[v0], cverts[v1], cverts[v2])
            for ei in range(3):
                qu = _quant_pos(pts[ei])
                qv = _quant_pos(pts[(ei + 1) % 3])
                edge_map.setdefault((qu, qv), []).append((grid, ti, ei))

        if not nav_tris:
            continue
        navm_key = tx.allocator.allocate()
        navm_raw = plugin.codec.encode(navm_key)
        mesh = NavMeshData(
            vertices=cverts,
            vertex_flags=[1] * len(cverts),
            triangles=nav_tris,
            external_connections=[],
            world_raw=world_raw,
            cell_or_grid=pack_cell_grid(grid[0], grid[1]),
            is_exterior=True,
        )
        cell_meshes[grid] = (navm_key, navm_raw, mesh)

    # 4. Wire strictly 1-to-1 reciprocal internal adjacencies AND cross-cell external_connections!
    internal_edges = 0
    external_links = 0
    merged_by_grid: dict[tuple[int, int], set[int]] = {g: set() for g in cell_meshes}

    def _get_edge(tri: NavTriangle, ei: int) -> int:
        return tri.e0 if ei == 0 else (tri.e1 if ei == 1 else tri.e2)

    def _set_edge(tri: NavTriangle, ei: int, val: int) -> None:
        if ei == 0:
            tri.e0 = val
        elif ei == 1:
            tri.e1 = val
        else:
            tri.e2 = val

    for grid, (navm_key, navm_raw, mesh) in cell_meshes.items():
        for ti, t in enumerate(mesh.triangles):
            pts = (mesh.vertices[t.v0], mesh.vertices[t.v1], mesh.vertices[t.v2])
            for ei in range(3):
                if _get_edge(t, ei) != 0xFFFF:
                    continue
                qu = _quant_pos(pts[ei])
                qv = _quant_pos(pts[(ei + 1) % 3])
                opp_list = edge_map.get((qv, qu))
                if not opp_list:
                    continue
                # Prefer an UNLINKED same-cell match first (strictly 1-to-1 reciprocal!)
                same = None
                for og, oti, oei in opp_list:
                    if og == grid and oti != ti and _get_edge(mesh.triangles[oti], oei) == 0xFFFF:
                        same = (og, oti, oei)
                        break
                if same is not None:
                    _, oti, oei = same
                    _set_edge(t, ei, oti)
                    _set_edge(mesh.triangles[oti], oei, ti)
                    internal_edges += 2
                else:
                    # Otherwise link reciprocally with an UNLINKED cross-cell neighbor!
                    other = None
                    for og, oti, oei in opp_list:
                        if og != grid and _get_edge(cell_meshes[og][2].triangles[oti], oei) == 0xFFFF:
                            other = (og, oti, oei)
                            break
                    if other is not None:
                        og, oti, oei = other
                        target_raw = cell_meshes[og][1]
                        target_mesh = cell_meshes[og][2]
                        target_tri = target_mesh.triangles[oti]
                        ext_idx_a = len(mesh.external_connections)
                        mesh.external_connections.append((0, target_raw, oti, oei))
                        _set_edge(t, ei, ext_idx_a)
                        t.ext_flags |= (TRI_EDGE0_EXT << ei)
                        merged_by_grid[grid].add(target_raw)

                        ext_idx_b = len(target_mesh.external_connections)
                        target_mesh.external_connections.append((0, navm_raw, ti, ei))
                        _set_edge(target_tri, oei, ext_idx_b)
                        target_tri.ext_flags |= (TRI_EDGE0_EXT << oei)
                        merged_by_grid[og].add(navm_raw)
                        external_links += 2

    # 5. Emit one NAVM record inside each cell's kind-9 (Temporary) child group
    nvmi_fields: list[Subrecord] = []
    total_tris = 0
    total_verts = 0
    navm_summary: list[dict] = []

    for grid in sorted(cell_meshes.keys()):
        navm_key, navm_raw, mesh = cell_meshes[grid]
        cell_node = plugin.get(overlay.cells[grid])
        if cell_node is None:
            continue
        tgroup = cell_children_group(plugin, cell_node, 9)
        nvnm_bytes = encode_nvnm(mesh)
        navm_tail = plugin.adapter.header_tail()
        if len(navm_tail) >= 8:
            navm_tail = navm_tail[:6] + b'\x01\x00'
        node = RecordNode.new(
            plugin.spec, 'NAVM', navm_raw,
            [Subrecord('NVNM', nvnm_bytes), Subrecord('MNAM', b'')],
            NAVM_FLAGS_EXTERIOR,
            navm_tail,
        )
        tgroup.append(node)

        cx = sum(v[0] for v in mesh.vertices) / len(mesh.vertices)
        cy = sum(v[1] for v in mesh.vertices) / len(mesh.vertices)
        cz = sum(v[2] for v in mesh.vertices) / len(mesh.vertices)
        nvmi_fields.append(Subrecord('NVMI', encode_nvmi(
            navm_raw, (cx, cy, cz), world_raw, mesh.cell_or_grid,
            merged_navms=sorted(merged_by_grid[grid]),
        )))
        total_tris += len(mesh.triangles)
        total_verts += len(mesh.vertices)
        navm_summary.append({
            'cell': list(grid),
            'navm': str(navm_key),
            'vertices': len(mesh.vertices),
            'triangles': len(mesh.triangles),
            'external_connections': len(mesh.external_connections),
        })

    # 6. Optional additive NAVI (0x00000FF1) override (disabled by default; Starfield loads per-cell NAVMs directly)
    if emit_navi and nvmi_fields:
        navi_raw = plugin.codec.encode(NAVI_KEY)
        navi_fields = (
            [Subrecord('NVER', struct.pack('<I', NAVM_VERSION))]
            + nvmi_fields
            + [Subrecord('NVPP', b'\x00' * 8)]
        )
        existing_navi = plugin.find(navi_raw)
        if existing_navi is not None:
            existing_navi.fields = navi_fields
        else:
            navi_grp = plugin.top_group('NAVI', create=True)
            navi_node = RecordNode.new(
                plugin.spec, 'NAVI', navi_raw, navi_fields, 0x0, plugin.adapter.header_tail(),
            )
            navi_grp.append(navi_node)

    return {
        'navms_created': len(navm_summary),
        'pkin_navmeshes_used': pkin_used,
        'pkin_triangles': pkin_tris,
        'obstacles_carved': carved_tris,
        'extra_triangles': len(extra_triangles),
        'vertices': total_verts,
        'triangles': total_tris,
        'internal_edges': internal_edges,
        'external_links': external_links,
        'cells': navm_summary,
    }
