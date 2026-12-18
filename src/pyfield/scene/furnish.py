"""Semantic interior furnishing: rooms from a modular kit, walkways kept clear, objects placed by role.

    rooms = rooms_from_tiles(tiles, step=4.0)                    # floor tiles (x, y, z) of one level each
    room = rooms[0]
    room.classify_edges(rails=[(x, y)], doors=[(x, y)])          # kit pieces near each open edge
    room.block_box(box)                                           # stairs, existing furniture
    room.reserve_walkways()                                       # door-to-door paths stay free
    placer = Placer(room, seed=7)
    placer.against_walls(item, count=4, gap=0.3)                  # backs to walls, facing into the room
    placer.cluster(table, chairs=[chair] * 4)                     # a table with chairs around it
    placer.near_door(desk, distance=4.0)                          # reception facing the entrance
    placements = placer.placements                                # (item, Transform)

Conventions: an item's footprint is its local OBND box; it faces its local +Y (the Bethesda convention, matching
the surgical beds and benches of The Clinic). Yaw follows the Starfield placement convention (`Transform.at`,
clockwise from above). Everything is deterministic for a given seed.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import hashlib
import math
from pathlib import Path
import random

from .graph import Scene, SceneNode
from .recipes import Recipe, stamp_recipe as _stamp_recipe
from .spatial import Box
from .transform import Transform

CELL = 0.25                          # occupancy resolution (m)
_SOLID_REASONS = frozenset({'obj', 'stairs', 'rail', 'existing', 'door'})
_ACCESS_OK_REASONS = frozenset({'', 'walk', 'door', 'service', 'access'})


def plugin_fingerprint(path) -> str:
    """SHA-256 hex digest of a baseline plugin file for repeatable synthesis checks."""
    h = hashlib.sha256()
    with open(Path(path), 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


@dataclass(frozen=True)
class Item:
    """A placeable base with its local footprint (OBND box min/max, metres) and optional access/service zones."""
    key: object                      # FormKey of the base
    name: str
    min: tuple                       # local box min (x, y, z)
    max: tuple                       # local box max (x, y, z)
    turn: float = 0.0                # extra yaw (deg): 90 puts a bed's long local X axis toward the wall
    access: tuple = (0.0, 0.0, 0.0, 0.0)   # (front, back, left, right) required approach clearance (m)
    service: tuple = (0.0, 0.0, 0.0, 0.0)  # (front, back, left, right) shareable bedside/maintenance zone (m)

    @property
    def width(self) -> float:        # along the wall
        return (self.max[1] - self.min[1]) if self.turn % 180 else (self.max[0] - self.min[0])

    @property
    def depth(self) -> float:        # away from the wall
        return (self.max[0] - self.min[0]) if self.turn % 180 else (self.max[1] - self.min[1])

    @property
    def height(self) -> float:
        return max(0.0, self.max[2] - self.min[2])

    def turned(self, deg: float = 90.0) -> 'Item':
        return Item(self.key, self.name, self.min, self.max, deg, self.access, self.service)


@dataclass
class Edge:
    tile: tuple                      # (i, j) tile the edge belongs to
    side: tuple                      # outward normal (dx, dy) in tile units
    a: tuple                         # end points (x, y)
    b: tuple
    kind: str = 'wall'               # wall / rail / door

    @property
    def inward(self) -> tuple:
        return (-self.side[0], -self.side[1])

    @property
    def mid(self) -> tuple:
        return ((self.a[0] + self.b[0]) / 2, (self.a[1] + self.b[1]) / 2)


@dataclass
class Room:
    """One level of one module: floor tiles on a regular grid at height z."""
    name: str
    z: float
    tiles: set                       # {(i, j)}
    step: float
    origin: tuple                    # world (x, y) of tile (0, 0)'s centre
    edges: list = field(default_factory=list)
    occ: dict = field(default_factory=dict)        # occupancy cell -> reason ('', 'walk', 'door', 'obj', ...)
    role: str = ''
    ceiling: float | None = None                   # clear ceiling height above room.z (None = unbounded)
    ceiling_zones: list = field(default_factory=list)  # [(x0, y0, x1, y1, height_or_None)]

    # -- geometry ----------------------------------------------------------------------------------
    def centre_of(self, tile) -> tuple:
        return (self.origin[0] + tile[0] * self.step, self.origin[1] + tile[1] * self.step)

    @property
    def area(self) -> float:
        return len(self.tiles) * self.step ** 2

    @property
    def centre(self) -> tuple:
        xs = [self.centre_of(t) for t in self.tiles]
        return (sum(x for x, _ in xs) / len(xs), sum(y for _, y in xs) / len(xs))

    def build(self):
        h = self.step / 2
        self.edges = []
        for (i, j) in sorted(self.tiles):
            cx, cy = self.centre_of((i, j))
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                if (i + dx, j + dy) in self.tiles:
                    continue
                if dx:
                    a, b = (cx + dx * h, cy - h), (cx + dx * h, cy + h)
                else:
                    a, b = (cx - h, cy + dy * h), (cx + h, cy + dy * h)
                self.edges.append(Edge((i, j), (dx, dy), a, b))
        self.occ = {}
        for t in self.tiles:
            cx, cy = self.centre_of(t)
            n = int(round(self.step / CELL))
            for u in range(n):
                for v in range(n):
                    self.occ[self._cell(cx - h + (u + 0.5) * CELL, cy - h + (v + 0.5) * CELL)] = ''
        return self

    @staticmethod
    def _cell(x, y):
        return (math.floor(x / CELL), math.floor(y / CELL))

    def classify_edges(self, rails=(), doors=(), radius: float = 1.6, connects=None):
        """Mark open edges as rail (mezzanine railings) or door (openings) from nearby kit pieces.

        `rails`/`doors` hold points (x, y) or world boxes (x0, y0, x1, y1). Kit pieces usually have their origin
        at the tile centre, so boxes are the reliable form: an edge belongs to a piece whose box contains its
        midpoint (0.4 m margin). Points match within `radius` of the midpoint. `connects(edge)` can veto doors that
        lead nowhere (a door socket in an outer wall is just a wall until a door module is attached).
        """
        def hit(mid, things):
            for t in things:
                if len(t) == 4:
                    if t[0] - 0.4 <= mid[0] <= t[2] + 0.4 and t[1] - 0.4 <= mid[1] <= t[3] + 0.4:
                        return True
                elif math.hypot(mid[0] - t[0], mid[1] - t[1]) <= radius:
                    return True
            return False
        for e in self.edges:
            if hit(e.mid, doors) and (connects is None or connects(e)):
                e.kind = 'door'
            elif hit(e.mid, rails):
                e.kind = 'rail'
        for e in self.edges:
            if e.kind == 'door':               # keep a 2.4 m wide, 2.5 m deep apron free inside each opening
                mx, my = e.mid
                ix, iy = e.inward
                self.block_rect(mx + ix * 1.25, my + iy * 1.25, 2.4 if ix == 0 else 2.5, 2.5 if ix == 0 else 2.4,
                                'door')
            elif e.kind == 'rail':             # keep railings reachable (0.8 m)
                mx, my = e.mid
                ix, iy = e.inward
                self.block_rect(mx + ix * 0.4, my + iy * 0.4, self.step if ix == 0 else 0.8,
                                0.8 if ix == 0 else self.step, 'rail')

    def wall_runs(self, kinds=('wall',)) -> list:
        """Collinear, contiguous edges of the given kinds merged into runs (one Edge per straight wall stretch)."""
        groups = {}
        for e in self.edges:
            if e.kind not in kinds:
                continue
            line = round(e.a[0], 3) if e.side[0] else round(e.a[1], 3)
            groups.setdefault((e.side, line), []).append(e)
        runs = []
        for (side, _), es in groups.items():
            along = 1 if side[0] else 0                 # vertical edges run along y, horizontal along x
            es.sort(key=lambda e: min(e.a[along], e.b[along]))
            cur = None
            for e in es:
                lo_, hi_ = sorted((e.a[along], e.b[along]))
                if cur is not None and abs(lo_ - cur[1]) < 1e-3:
                    cur[1] = hi_
                else:
                    if cur is not None:
                        runs.append(cur)
                    cur = [lo_, hi_, e]
            if cur is not None:
                runs.append(cur)
        out = []
        for lo_, hi_, e in runs:
            if e.side[0]:
                a, b = (e.a[0], lo_), (e.a[0], hi_)
            else:
                a, b = (lo_, e.a[1]), (hi_, e.a[1])
            out.append(Edge(e.tile, e.side, a, b, e.kind))
        return out

    # -- occupancy ---------------------------------------------------------------------------------------
    def block_rect(self, cx, cy, w, d, reason='obj', *, overwrite=('',)):
        allowed = set(overwrite)
        for u in range(math.floor((cx - w / 2) / CELL), math.floor((cx + w / 2) / CELL) + 1):
            for v in range(math.floor((cy - d / 2) / CELL), math.floor((cy + d / 2) / CELL) + 1):
                if (u, v) in self.occ and self.occ[(u, v)] in allowed:
                    self.occ[(u, v)] = reason

    def block_box(self, xy_box, reason='obj', margin=0.2):
        x0, y0, x1, y1 = xy_box
        self.block_rect((x0 + x1) / 2, (y0 + y1) / 2, x1 - x0 + 2 * margin, y1 - y0 + 2 * margin, reason)

    def reserve_zone(self, xy_box, reason='existing', margin=0.0):
        """Protect an existing or reserved area from new furniture placements."""
        self.block_box(xy_box, reason=reason, margin=margin)

    def set_ceiling_box(self, xy_box, height: float | None):
        """Override clear ceiling height over `(x0, y0, x1, y1)`. `height=None` marks an open atrium void."""
        x0, y0, x1, y1 = xy_box
        self.ceiling_zones.append((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1), height))

    def headroom_at(self, x: float, y: float) -> float | None:
        """Clear ceiling height above `room.z` at `(x, y)`, or `None` in an open void / unbounded room."""
        for x0, y0, x1, y1, h in reversed(self.ceiling_zones):
            if x0 <= x <= x1 and y0 <= y <= y1:
                return h
        return self.ceiling

    def has_ceiling_at(self, x: float, y: float) -> bool:
        return self.headroom_at(x, y) is not None

    def fits_headroom(self, x: float, y: float, w: float, d: float, height: float) -> bool:
        """True if every sampled point of the `(x, y, w, d)` footprint has clear height >= `height`."""
        if height <= 0.0:
            return True
        hw, hd = w / 2, d / 2
        for px, py in ((x, y), (x - hw, y - hd), (x + hw, y - hd), (x - hw, y + hd), (x + hw, y + hd)):
            h = self.headroom_at(px, py)
            if h is not None and height > h + 1e-6:
                return False
        return True

    def lighting_gaps(self, lights, *, default_radius: float = 5.0, sample_step: float = 1.0,
                      z_tolerance: float = 3.0) -> list[tuple[float, float]]:
        """Floor sample points in this room outside every nearby light's radius."""
        parsed = []
        for lt in lights:
            if isinstance(lt, (tuple, list)):
                lx, ly, lz = lt[0], lt[1], lt[2]
                rad = float(lt[3]) if len(lt) > 3 else default_radius
            else:
                pos = getattr(lt, 'position', None) or (lt.x, lt.y, lt.z)
                lx, ly, lz = pos[0], pos[1], pos[2]
                rad = float(getattr(lt, 'radius', None) or getattr(lt, 'effective_radius', None) or default_radius)
            if abs(lz - self.z) <= z_tolerance:
                parsed.append((lx, ly, rad))
        stride = max(1, int(round(sample_step / CELL)))
        gaps = []
        for (u, v) in sorted(self.occ):
            if u % stride != 0 or v % stride != 0:
                continue
            x, y = (u + 0.5) * CELL, (v + 0.5) * CELL
            if not any(math.hypot(x - lx, y - ly) <= rad for lx, ly, rad in parsed):
                gaps.append((round(x, 3), round(y, 3)))
        return gaps

    def free(self, x, y) -> bool:
        return self.occ.get(self._cell(x, y)) == ''

    def reserve_walkways(self, width: float = 1.6, extra_points=()):
        """Keep paths between every door (and extra points such as stair tops) free."""
        anchors = [e.tile for e in self.edges if e.kind == 'door']
        anchors += [self._tile_at(x, y) for x, y in extra_points]
        anchors = [a for a in dict.fromkeys(anchors) if a in self.tiles]
        if len(anchors) < 2:
            return
        cx, cy = self.centre
        hub = min(self.tiles, key=lambda t: math.hypot(self.centre_of(t)[0] - cx, self.centre_of(t)[1] - cy))
        for a in anchors:
            path = self._path(hub, a)
            for t in path:
                cx, cy = self.centre_of(t)
                self.block_rect(cx, cy, width, width, 'walk')
            for p, q in zip(path, path[1:]):          # and between consecutive tiles
                (x0, y0), (x1, y1) = self.centre_of(p), self.centre_of(q)
                self.block_rect((x0 + x1) / 2, (y0 + y1) / 2, width + abs(x1 - x0), width + abs(y1 - y0), 'walk')

    def _tile_at(self, x, y):
        return (round((x - self.origin[0]) / self.step), round((y - self.origin[1]) / self.step))

    def _path(self, a, b, wall_cost: float = 4.0):
        """Cheapest tile path; tiles along walls cost more, so walkways run down the middle and leave walls free."""
        import heapq
        walled = {e.tile for e in self.edges if e.kind == 'wall'}
        dist, prev = {a: 0.0}, {a: None}
        heap = [(0.0, a)]
        while heap:
            d, t = heapq.heappop(heap)
            if t == b:
                break
            if d > dist.get(t, math.inf):
                continue
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                n = (t[0] + dx, t[1] + dy)
                if n not in self.tiles:
                    continue
                nd = d + (wall_cost if n in walled and n != b else 1.0)
                if nd < dist.get(n, math.inf):
                    dist[n], prev[n] = nd, t
                    heapq.heappush(heap, (nd, n))
        if b not in prev:
            return []
        out, t = [], b
        while t is not None:
            out.append(t)
            t = prev[t]
        return out[::-1]


def rooms_from_tiles(tiles, step: float, name_prefix: str = 'R', z_tolerance: float = 1.0) -> list:
    """Group floor tile centres (x, y, z) into rooms: connected tiles on one level."""
    if not tiles:
        return []
    x0 = min(t[0] for t in tiles)
    y0 = min(t[1] for t in tiles)
    by_level = {}
    for x, y, z in tiles:
        key = round(z / z_tolerance)
        by_level.setdefault(key, set()).add((round((x - x0) / step), round((y - y0) / step), z))
    rooms = []
    for level, cells in sorted(by_level.items()):
        grid = {(i, j): z for i, j, z in cells}
        seen = set()
        for start in sorted(grid):
            if start in seen:
                continue
            comp, stack = set(), [start]
            seen.add(start)
            while stack:
                t = stack.pop()
                comp.add(t)
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    n = (t[0] + dx, t[1] + dy)
                    if n in grid and n not in seen:
                        seen.add(n)
                        stack.append(n)
            z = sum(grid[t] for t in comp) / len(comp)
            rooms.append(Room(f'{name_prefix}{len(rooms)}', z, comp, step, (x0, y0)).build())
    return rooms


# -- placement ----------------------------------------------------------------------------------------------

def yaw_facing(nx: float, ny: float) -> float:
    """Yaw (degrees, Starfield convention: clockwise from above) turning local +Y toward (nx, ny)."""
    return math.degrees(math.atan2(nx, ny))


@dataclass
class Placement:
    item: Item
    transform: Transform
    role: str = ''
    note: str = ''


class Placer:
    def __init__(self, room: Room, seed: int = 0):
        self.room = room
        self.rng = random.Random(f'{room.name}:{seed}')
        self.placements = []
        self.stamped_groups = []         # SceneNode groups produced by stamp_recipe
        self._stamped_placement_ids = set()
        self.failed = []                 # (item name, reason)
        self._recipe_seq = 0

    # footprint of an item at (x, y) with local +Y facing (nx, ny): axis-aligned rectangle (kit is axis-aligned)
    @staticmethod
    def _rect(item: Item, x, y, nx, ny):
        if abs(nx) > abs(ny):            # facing along x: width runs along y
            return (x, y, item.depth, item.width)
        return (x, y, item.width, item.depth)

    def _fits(self, x, y, w, d, *, allow_service: bool = False) -> bool:
        r = self.room
        allowed = ('', 'service') if allow_service else ('',)
        for u in range(math.floor((x - w / 2) / CELL), math.floor((x + w / 2) / CELL) + 1):
            for v in range(math.floor((y - d / 2) / CELL), math.floor((y + d / 2) / CELL) + 1):
                if r.occ.get((u, v)) not in allowed:
                    return False
        return True

    @staticmethod
    def _side_rects(x, y, w, d, nx, ny, margins):
        """World-axis rectangles for `(front, back, left, right)` zones around `(x, y, w, d)`."""
        front, back, left, right = margins
        # Normalize cardinal facing (fx, fy) and right-hand vector (rx, ry) = (fy, -fx)
        if abs(nx) > abs(ny):
            fx, fy = (1.0 if nx > 0 else -1.0), 0.0
            along_f, along_s = w, d
        else:
            fx, fy = 0.0, (1.0 if ny > 0 else -1.0)
            along_f, along_s = d, w
        rx, ry = fy, -fx
        out = []
        for dist, vx, vy, span_perp, half_base in (
            (front, fx, fy, along_s, along_f / 2),
            (back, -fx, -fy, along_s, along_f / 2),
            (left, -rx, -ry, along_f, along_s / 2),
            (right, rx, ry, along_f, along_s / 2),
        ):
            if dist <= 1e-6:
                continue
            cx = x + vx * (half_base + dist / 2)
            cy = y + vy * (half_base + dist / 2)
            rw = dist if abs(vx) > abs(vy) else span_perp
            rd = span_perp if abs(vx) > abs(vy) else dist
            out.append((cx, cy, rw, rd))
        return out

    def _fits_access(self, item: Item, x, y, nx, ny) -> bool:
        if not any(v > 0 for v in item.access):
            return True
        _, _, w, d = self._rect(item, x, y, nx, ny)
        r = self.room
        for cx, cy, rw, rd in self._side_rects(x, y, w, d, nx, ny, item.access):
            for u in range(math.floor((cx - rw / 2) / CELL), math.floor((cx + rw / 2) / CELL) + 1):
                for v in range(math.floor((cy - rd / 2) / CELL), math.floor((cy + rd / 2) / CELL) + 1):
                    if r.occ.get((u, v)) not in _ACCESS_OK_REASONS:
                        return False
        return True

    def _commit(self, item: Item, x, y, nx, ny, role, note='', margin=0.15):
        yaw = yaw_facing(nx, ny) + item.turn
        # place so the box centre lands on (x, y): the origin is offset by the rotated local box centre
        lcx, lcy = (item.min[0] + item.max[0]) / 2, (item.min[1] + item.max[1]) / 2
        t0 = Transform.at(0, 0, 0, yaw_deg=yaw)
        ox, oy, _ = t0.apply((lcx, lcy, 0.0))
        t = Transform.at(x - ox, y - oy, self.room.z, yaw_deg=yaw)
        _, _, w, d = self._rect(item, x, y, nx, ny)
        self.room.block_rect(x, y, w + 2 * margin, d + 2 * margin, 'obj', overwrite=('', 'service'))
        for cx, cy, rw, rd in self._side_rects(x, y, w, d, nx, ny, item.access):
            self.room.block_rect(cx, cy, rw, rd, 'access', overwrite=('', 'service'))
        for cx, cy, rw, rd in self._side_rects(x, y, w, d, nx, ny, item.service):
            self.room.block_rect(cx, cy, rw, rd, 'service', overwrite=('',))
        p = Placement(item, t, role, note)
        self.placements.append(p)
        return p

    def try_place(self, item: Item, x, y, nx, ny, role='', note='', *, allow_service: bool = False):
        _, _, w, d = self._rect(item, x, y, nx, ny)
        if not self.room.fits_headroom(x, y, w, d, item.height):
            return None
        if not self._fits(x, y, w + 0.1, d + 0.1, allow_service=allow_service):
            return None
        if not self._fits_access(item, x, y, nx, ny):
            return None
        return self._commit(item, x, y, nx, ny, role, note)

    def stamp_recipe(self, recipe: Recipe, x: float, y: float, nx: float, ny: float, *,
                     role: str = '', jitter=None, prefix: str | None = None,
                     mirror_x: bool = False, margin: float = 0.1) -> SceneNode | None:
        """Fit a `Recipe`'s full local envelope at `(x, y)` facing `(nx, ny)` and stamp all its pieces."""
        lb = recipe.local_bounds()
        env = Item(recipe.anchor_base, recipe.name, lb.min, lb.max)
        _, _, w, d = self._rect(env, x, y, nx, ny)
        if not self.room.fits_headroom(x, y, w, d, env.height):
            return None
        if not self._fits(x, y, w + 0.1, d + 0.1):
            return None
        yaw = yaw_facing(nx, ny)
        lcx = -(lb.min[0] + lb.max[0]) / 2 if mirror_x else (lb.min[0] + lb.max[0]) / 2
        lcy = (lb.min[1] + lb.max[1]) / 2
        t0 = Transform.at(0, 0, 0, yaw_deg=yaw)
        ox, oy, _ = t0.apply((lcx, lcy, 0.0))
        z_base = self.room.z - lb.min[2] if lb.min[2] < -0.05 else self.room.z
        at = Transform.at(x - ox, y - oy, z_base, yaw_deg=yaw)
        self._recipe_seq += 1
        grp_prefix = prefix or f'{self.room.name}/{recipe.name}_{self._recipe_seq}'
        group = _stamp_recipe(recipe, at, prefix=grp_prefix, jitter=jitter, rng=self.rng, mirror_x=mirror_x)
        self.stamped_groups.append(group)
        self.room.block_rect(x, y, w + 2 * margin, d + 2 * margin, 'obj', overwrite=('', 'service'))
        by_id = {p.id: p for p in recipe.pieces}
        for child, world in group.walk():
            if child.base is None:
                continue
            orig_id = child.id.split('/')[-1]
            rp = by_id.get(orig_id)
            b = rp.bounds if rp and rp.bounds is not None else Box((0, 0, 0), (0, 0, 0))
            it = Item(child.base, orig_id, b.min, b.max)
            p = Placement(it, world, role or (rp.role if rp else ''), recipe.name)
            self.placements.append(p)
            self._stamped_placement_ids.add(id(p))
        return group

    def against_walls_recipes(self, recipes, count: int, *, gap: float = 0.35, kinds=('wall',),
                              role: str = '', clearance: float = 0.05, prefer=None,
                              jitter=None, avoid_repeat: bool = True, shuffle: bool = True,
                              mirror_x: bool = False) -> int:
        """Stamp up to `count` recipe instances along walls, alternating variants so adjacent bays vary."""
        variants = list(recipes) if isinstance(recipes, (list, tuple)) else [recipes]
        if not variants:
            return 0
        edges = self.room.wall_runs(kinds)
        if prefer is not None:
            edges.sort(key=lambda e: math.hypot(e.mid[0] - prefer[0], e.mid[1] - prefer[1]))
        elif shuffle:
            self.rng.shuffle(edges)
        placed = 0
        last_idx = -1
        for e in edges:
            ix, iy = e.inward
            length = math.hypot(e.b[0] - e.a[0], e.b[1] - e.a[1])
            if length <= 1e-6:
                continue
            ux, uy = (e.b[0] - e.a[0]) / length, (e.b[1] - e.a[1]) / length
            s = gap
            while s < length - gap and placed < count:
                order = list(range(len(variants)))
                self.rng.shuffle(order)
                if avoid_repeat and last_idx in order and len(order) > 1:
                    order.remove(last_idx)
                    order.append(last_idx)
                hit = False
                for idx in order:
                    rec = variants[idx]
                    lb = rec.local_bounds()
                    w = lb.max[0] - lb.min[0]
                    d = lb.max[1] - lb.min[1]
                    if s + w > length - gap + 1e-6:
                        continue
                    cx = e.a[0] + ux * (s + w / 2) + ix * (d / 2 + clearance)
                    cy = e.a[1] + uy * (s + w / 2) + iy * (d / 2 + clearance)
                    if self.stamp_recipe(rec, cx, cy, ix, iy, role=role, jitter=jitter, mirror_x=mirror_x):
                        placed += 1
                        last_idx = idx
                        s += w + gap
                        hit = True
                        break
                if not hit:
                    s += 0.25
            if placed >= count:
                break
        if placed < count:
            self.failed.append((variants[0].name, f'{placed}/{count} recipe walls'))
        return placed

    def to_scene(self, name: str | None = None, prefix: str = 'furnish') -> Scene:
        """Convert all placed items and stamped recipe groups into a `Scene` ready for `compile_scene`."""
        scene = Scene(name or f'{self.room.name}_furnished')
        for g in self.stamped_groups:
            scene.add(g)
        seq = 0
        for p in self.placements:
            if id(p) in self._stamped_placement_ids:
                continue
            seq += 1
            tags = tuple(t for t in (f'role:{p.role}' if p.role else '', p.note) if t)
            scene.add(SceneNode(
                id=f'{prefix}/{self.room.name}/{p.item.name}_{seq}',
                base=p.item.key,
                transform=p.transform,
                tags=tags,
            ))
        return scene

    def against_walls(self, items, count: int, gap: float = 0.25, kinds=('wall',), role='', shuffle=True,
                      clearance: float = 0.05, prefer=None):
        """Up to `count` items backed onto edges of the given kinds, facing into the room. `items` is one Item or a
        list cycled through; `prefer` is a point (x, y): edges closest to it are used first."""
        items = items if isinstance(items, list) else [items]
        edges = self.room.wall_runs(kinds)
        if prefer is not None:
            edges.sort(key=lambda e: math.hypot(e.mid[0] - prefer[0], e.mid[1] - prefer[1]))
        elif shuffle:
            self.rng.shuffle(edges)
        placed = 0
        k = 0
        for e in edges:
            ix, iy = e.inward
            length = math.hypot(e.b[0] - e.a[0], e.b[1] - e.a[1])
            ux, uy = (e.b[0] - e.a[0]) / length, (e.b[1] - e.a[1]) / length
            s = gap
            while s < length - gap and placed < count:
                item = items[k % len(items)]
                w = item.width
                if s + w > length - gap + 1e-6:
                    break
                cx = e.a[0] + ux * (s + w / 2) + ix * (item.depth / 2 + clearance)
                cy = e.a[1] + uy * (s + w / 2) + iy * (item.depth / 2 + clearance)
                if self.try_place(item, cx, cy, ix, iy, role):
                    placed += 1
                    k += 1
                    s += w + gap
                else:
                    s += 0.25
            if placed >= count:
                break
        if placed < count:
            self.failed.append((items[0].name, f'{placed}/{count} against walls'))
        return placed

    def rows(self, item: Item, count: int, spacing: float = 0.6, role=''):
        """Beds and similar in rows with heads to the walls (against_walls with wider gaps)."""
        return self.against_walls(item, count, gap=spacing, role=role)

    def open_spots(self, w: float, d: float, step: float = 0.5):
        """Free positions on open floor where a w x d rectangle fits, ordered from the room centre outward."""
        cx, cy = self.room.centre
        pts = []
        for (u, v), reason in self.room.occ.items():
            if reason == '' and u % int(step / CELL) == 0 and v % int(step / CELL) == 0:
                x, y = (u + 0.5) * CELL, (v + 0.5) * CELL
                if self._fits(x, y, w, d):
                    pts.append((math.hypot(x - cx, y - cy), x, y))
        pts.sort()
        return [(x, y) for _, x, y in pts]

    def cluster(self, table: Item, chairs, count: int = 1, role='', facing=(0, 1)):
        """`count` tables on open floor, each with chairs on its sides facing it."""
        made = 0
        chairs = chairs if isinstance(chairs, list) else [chairs]
        ring = max(table.width, table.depth) + 2 * max(c.depth for c in chairs) + 0.8
        for x, y in self.open_spots(ring, ring):
            if made >= count:
                break
            if not self._fits(x, y, ring, ring):
                continue
            t = self._commit(table, x, y, facing[0], facing[1], role)
            offsets = [(0, table.depth / 2 + 0.45, 0, -1), (0, -table.depth / 2 - 0.45, 0, 1),
                       (table.width / 2 + 0.45, 0, -1, 0), (-table.width / 2 - 0.45, 0, 1, 0)]
            for c, (dx, dy, nx, ny) in zip(chairs, offsets):
                self._commit(c, x + dx, y + dy, nx, ny, role, margin=0.05)
            made += 1
        if made < count:
            self.failed.append((table.name, f'{made}/{count} clusters'))
        return made

    def near_door(self, item: Item, distance: float = 4.0, role=''):
        """One item on open floor `distance` m inside the nearest door, facing that door."""
        doors = [e for e in self.room.edges if e.kind == 'door']
        for e in doors:
            mx, my = e.mid
            ix, iy = e.inward
            for extra in (0.0, 0.5, 1.0, -0.5, 1.5, 2.0):
                for side in (0.0, 1.5, -1.5, 3.0, -3.0):
                    x = mx + ix * (distance + extra) + (-iy) * side
                    y = my + iy * (distance + extra) + ix * side
                    p = self.try_place(item, x, y, -ix, -iy, role, note='faces the entrance')
                    if p:
                        return p
        self.failed.append((item.name, 'no spot near a door'))
        return None

    def scatter(self, item: Item, count: int, role=''):
        """Items on free open floor (planters, standing lamps)."""
        made = 0
        spots = self.open_spots(item.width + 0.6, item.depth + 0.6, step=1.0)
        self.rng.shuffle(spots)
        for x, y in spots:
            if made >= count:
                break
            if self.try_place(item, x, y, 0, 1, role):
                made += 1
        return made


def plan_png(rooms, placements, path, scale: float = 6.0):
    """Top-down plan: floor grey, walls dark, doors green, rails blue, walkways light, objects white boxes."""
    import struct
    import zlib
    xs = [r.centre_of(t)[0] for r in rooms for t in r.tiles]
    ys = [r.centre_of(t)[1] for r in rooms for t in r.tiles]
    step = rooms[0].step
    x0, y0 = min(xs) - step, min(ys) - step
    W = int((max(xs) - min(xs) + 2 * step) * scale) + 1
    H = int((max(ys) - min(ys) + 2 * step) * scale) + 1
    img = bytearray([18, 18, 22] * (W * H))

    def put(x, y, c):
        u, v = int((x - x0) * scale), H - 1 - int((y - y0) * scale)
        if 0 <= u < W and 0 <= v < H:
            img[3 * (v * W + u):3 * (v * W + u) + 3] = bytes(c)
    colours = {'': (70, 70, 78), 'walk': (110, 110, 96), 'door': (40, 140, 60), 'rail': (50, 80, 150),
               'obj': (90, 90, 100), 'stairs': (130, 60, 60)}
    for r in rooms:
        for (u, v), reason in r.occ.items():
            for a in range(2):
                for b in range(2):
                    put((u + a * 0.5) * CELL, (v + b * 0.5) * CELL, colours.get(reason, (90, 90, 100)))
        for e in r.edges:
            c = {'wall': (230, 230, 235), 'door': (40, 220, 80), 'rail': (80, 140, 255)}[e.kind]
            n = int(math.hypot(e.b[0] - e.a[0], e.b[1] - e.a[1]) * scale)
            for k in range(n + 1):
                put(e.a[0] + (e.b[0] - e.a[0]) * k / max(n, 1), e.a[1] + (e.b[1] - e.a[1]) * k / max(n, 1), c)
    for p in placements:
        it, t = p.item, p.transform
        corners = [t.apply((it.min[0], it.min[1], 0)), t.apply((it.max[0], it.min[1], 0)),
                   t.apply((it.max[0], it.max[1], 0)), t.apply((it.min[0], it.max[1], 0))]
        for a, b in zip(corners, corners[1:] + corners[:1]):
            n = int(math.hypot(b[0] - a[0], b[1] - a[1]) * scale) + 1
            for k in range(n + 1):
                put(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n, (255, 210, 90))
        front = t.apply(((it.min[0] + it.max[0]) / 2, it.max[1] + 0.3, 0))
        put(front[0], front[1], (255, 80, 80))
    raw = b''.join(b'\0' + bytes(img[3 * y * W:3 * (y + 1) * W]) for y in range(H))

    def chunk(tag, body):
        return struct.pack('>I', len(body)) + tag + body + struct.pack('>I', zlib.crc32(tag + body) & 0xFFFFFFFF)
    with open(path, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', W, H, 8, 2, 0, 0, 0)) +
                chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b''))


# -- multi-deck circulation & ceiling light synthesis -------------------------------------------------------

@dataclass(frozen=True)
class CirculationEdge:
    """Directed or undirected connection between two rooms (doorway, stair, or XTEL teleport)."""
    source: str
    target: str
    kind: str = 'door'               # door | stair | teleport
    point_a: tuple | None = None
    point_b: tuple | None = None


class CirculationGraph:
    """Explicit room-to-room reachability graph across decks via doors, stairs, and teleports."""

    def __init__(self, rooms=()):
        self.rooms: dict[str, Room] = {}
        self.edges: list[CirculationEdge] = []
        self._adj: dict[str, list[CirculationEdge]] = {}
        for r in rooms:
            self.add_room(r)

    def add_room(self, room: Room) -> None:
        self.rooms[room.name] = room
        self._adj.setdefault(room.name, [])

    def connect(self, a: str, b: str, kind: str = 'door', *,
                bidirectional: bool = True, point_a=None, point_b=None) -> None:
        self._adj.setdefault(a, [])
        self._adj.setdefault(b, [])
        e1 = CirculationEdge(a, b, kind, point_a, point_b)
        self.edges.append(e1)
        self._adj[a].append(e1)
        if bidirectional:
            e2 = CirculationEdge(b, a, kind, point_b, point_a)
            self.edges.append(e2)
            self._adj[b].append(e2)

    def auto_connect_doors(self, *, xy_tol: float = 0.8, z_tol: float = 1.0) -> int:
        """Connect rooms whose `'door'` edges face each other within `(xy_tol, z_tol)`."""
        room_list = list(self.rooms.values())
        added = 0
        seen = set()
        for i, ra in enumerate(room_list):
            doors_a = [e for e in ra.edges if e.kind == 'door']
            for rb in room_list[i + 1:]:
                if abs(ra.z - rb.z) > z_tol:
                    continue
                doors_b = [e for e in rb.edges if e.kind == 'door']
                for ea in doors_a:
                    for eb in doors_b:
                        if math.hypot(ea.mid[0] - eb.mid[0], ea.mid[1] - eb.mid[1]) <= xy_tol:
                            key = (ra.name, rb.name)
                            if key not in seen:
                                seen.add(key)
                                self.connect(ra.name, rb.name, 'door', point_a=ea.mid, point_b=eb.mid)
                                added += 1
        return added

    def room_containing(self, x: float, y: float, z: float, *, z_tol: float = 1.5) -> Room | None:
        """Find the room whose floor occupancy covers `(x, y)` closest to `z`."""
        best, best_dz = None, z_tol + 1.0
        for r in self.rooms.values():
            dz = abs(r.z - z)
            if dz <= z_tol and r._cell(x, y) in r.occ and dz < best_dz:
                best, best_dz = r, dz
        return best

    def add_teleport_links(self, pairs, *, z_tol: float = 1.5) -> int:
        """Connect rooms from `((ax, ay, az), (bx, by, bz))` teleport endpoint pairs (e.g. XTEL doors)."""
        added = 0
        for pa, pb in pairs:
            ra = self.room_containing(pa[0], pa[1], pa[2], z_tol=z_tol)
            rb = self.room_containing(pb[0], pb[1], pb[2], z_tol=z_tol)
            if ra is not None and rb is not None and ra.name != rb.name:
                self.connect(ra.name, rb.name, 'teleport', point_a=pa, point_b=pb)
                added += 1
        return added

    def reachable_from(self, start: str) -> set[str]:
        if start not in self._adj:
            return set()
        visited = {start}
        q = deque([start])
        while q:
            cur = q.popleft()
            for e in self._adj.get(cur, ()):
                if e.target not in visited:
                    visited.add(e.target)
                    q.append(e.target)
        return visited

    def unreachable_from(self, start: str) -> set[str]:
        return set(self.rooms) - self.reachable_from(start)

    def shortest_path(self, start: str, goal: str) -> list[str]:
        if start not in self._adj or goal not in self._adj:
            return []
        if start == goal:
            return [start]
        prev = {start: None}
        q = deque([start])
        while q:
            cur = q.popleft()
            for e in self._adj.get(cur, ()):
                if e.target not in prev:
                    prev[e.target] = cur
                    if e.target == goal:
                        path, n = [], goal
                        while n is not None:
                            path.append(n)
                            n = prev[n]
                        return path[::-1]
                    q.append(e.target)
        return []


def suggest_ceiling_lights(
    room: Room,
    *,
    spacing: float = 6.0,
    fixture_drop: float = 0.15,
    default_height: float = 2.8,
    avoid_voids: bool = True,
) -> list[tuple[float, float, float]]:
    """Synthesize ceiling-mounted light coordinates `(x, y, z)` covering `room` while skipping open voids."""
    if not room.occ:
        return []
    xs = [(u + 0.5) * CELL for u, _ in room.occ]
    ys = [(v + 0.5) * CELL for _, v in room.occ]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    nx = max(1, int(math.ceil((x1 - x0) / spacing)))
    ny = max(1, int(math.ceil((y1 - y0) / spacing)))
    dx = (x1 - x0) / nx
    dy = (y1 - y0) / ny
    out: list[tuple[float, float, float]] = []
    for i in range(nx):
        for j in range(ny):
            px = x0 + (i + 0.5) * dx
            py = y0 + (j + 0.5) * dy
            if room._cell(px, py) not in room.occ:
                continue
            h = room.headroom_at(px, py)
            if avoid_voids and h is None:
                continue
            z = room.z + (h if h is not None else default_height) - fixture_drop
            out.append((round(px, 3), round(py, 3), round(z, 3)))
    return out
