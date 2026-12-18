"""Arrangement recipes: extract, store, remix, and stamp relative-transform assemblies.

Captures an anchor object plus its nearby companion pieces and carried tabletop items as exact
relative transforms (preserving scale, tilt, and intentional overlaps), then stamps them into
new rooms or scenes with optional seeded jitter and rigid carried-item attachment.

Works uniformly over `SceneNode`, `ExpandedRef`, `RuntimeRef`, or any object exposing `.base`
and `.transform`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import random

from ..core.formids import FormKey
from .graph import Blueprint, SceneNode
from .spatial import Box, world_box
from .transform import DEFAULT_CONVENTION, Transform, mat_mul, matrix_to_euler

RECIPE_VERSION = 1


def _ref_base(ref) -> FormKey | None:
    b = getattr(ref, 'base', None)
    if isinstance(b, FormKey):
        return b
    if isinstance(b, str):
        return FormKey.parse(b)
    return None


def _ref_transform(ref, convention=DEFAULT_CONVENTION) -> Transform:
    t = getattr(ref, 'transform', None)
    if isinstance(t, Transform):
        return t
    pos = getattr(ref, 'position', None)
    rot = getattr(ref, 'rotation', (0.0, 0.0, 0.0))
    scale = getattr(ref, 'scale', 1.0)
    if pos is not None:
        return Transform(tuple(pos), tuple(rot), float(scale if scale is not None else 1.0), convention)
    raise TypeError(f'expected object with .transform or .position, got {type(ref).__name__}')


def _ref_id(ref, fallback: str) -> str:
    for attr in ('id', 'editor_id', 'base_editor_id'):
        v = getattr(ref, attr, None)
        if isinstance(v, str) and v:
            return v
    return fallback


@dataclass
class RecipePiece:
    """One object in an arrangement recipe, positioned relative to the recipe's anchor."""
    id: str
    base: FormKey
    transform: Transform = field(default_factory=Transform)
    role: str = ''
    carried_by: str | None = None
    movable: bool = False
    persistent: bool = False
    disabled: bool = False
    bounds: Box | None = None
    tags: tuple[str, ...] = ()

    def __post_init__(self):
        if isinstance(self.base, str):
            self.base = FormKey.parse(self.base)

    def to_dict(self) -> dict:
        d = {
            'id': self.id,
            'base': str(self.base),
            'transform': self.transform.to_dict(),
        }
        if self.role:
            d['role'] = self.role
        if self.carried_by:
            d['carried_by'] = self.carried_by
        if self.movable:
            d['movable'] = True
        if self.persistent:
            d['persistent'] = True
        if self.disabled:
            d['disabled'] = True
        if self.bounds is not None:
            d['bounds'] = {'min': [round(v, 6) for v in self.bounds.min],
                           'max': [round(v, 6) for v in self.bounds.max]}
        if self.tags:
            d['tags'] = list(self.tags)
        return d

    @classmethod
    def from_dict(cls, d: dict, convention=DEFAULT_CONVENTION) -> 'RecipePiece':
        b = d.get('bounds')
        box = Box(tuple(float(v) for v in b['min']), tuple(float(v) for v in b['max'])) if b else None
        return cls(
            id=d['id'],
            base=FormKey.parse(d['base']),
            transform=Transform.from_dict(d.get('transform', {}), convention),
            role=d.get('role', ''),
            carried_by=d.get('carried_by'),
            movable=d.get('movable', False),
            persistent=d.get('persistent', False),
            disabled=d.get('disabled', False),
            bounds=box,
            tags=tuple(d.get('tags', ())),
        )


@dataclass
class Recipe:
    """Reusable multi-object arrangement stored relative to its anchor object."""
    name: str
    anchor_base: FormKey
    pieces: list[RecipePiece] = field(default_factory=list)
    variant: str = ''
    source: str = ''
    metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        if isinstance(self.anchor_base, str):
            self.anchor_base = FormKey.parse(self.anchor_base)

    def local_bounds(self) -> Box:
        """Combined AABB of every piece in anchor-local coordinates."""
        if not self.pieces:
            return Box((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        boxes = [world_box(p.bounds, p.transform) for p in self.pieces]
        return Box(
            tuple(min(b.min[i] for b in boxes) for i in range(3)),
            tuple(max(b.max[i] for b in boxes) for i in range(3)),
        )

    def to_blueprint(self, name: str | None = None) -> Blueprint:
        """Convert to a `Blueprint` so it can be instantiated directly into any `Scene`."""
        nodes = [
            SceneNode(
                id=p.id,
                base=p.base,
                transform=p.transform,
                persistent=p.persistent,
                disabled=p.disabled,
                tags=tuple(p.tags) + ((f'role:{p.role}',) if p.role else ()),
            )
            for p in self.pieces
        ]
        return Blueprint(
            name or (f'{self.name}_{self.variant}' if self.variant else self.name),
            nodes,
            description=f'recipe {self.name!r} ({len(nodes)} pieces)',
            source=self.source,
        )

    def to_dict(self) -> dict:
        d = {
            'recipe_version': RECIPE_VERSION,
            'name': self.name,
            'anchor_base': str(self.anchor_base),
            'pieces': [p.to_dict() for p in self.pieces],
        }
        if self.variant:
            d['variant'] = self.variant
        if self.source:
            d['source'] = self.source
        if self.metadata:
            d['metadata'] = dict(self.metadata)
        return d

    @classmethod
    def from_dict(cls, d: dict, convention=DEFAULT_CONVENTION) -> 'Recipe':
        return cls(
            name=d['name'],
            anchor_base=FormKey.parse(d['anchor_base']),
            pieces=[RecipePiece.from_dict(p, convention) for p in d.get('pieces', [])],
            variant=d.get('variant', ''),
            source=d.get('source', ''),
            metadata=dict(d.get('metadata', {})),
        )

    def save(self, path) -> Path:
        p = Path(path)
        p.write_text(json.dumps(self.to_dict(), indent=2), encoding='utf-8')
        return p

    @classmethod
    def load(cls, path, convention=DEFAULT_CONVENTION) -> 'Recipe':
        return cls.from_dict(json.loads(Path(path).read_text(encoding='utf-8')), convention)


def detect_companions(
    refs: list,
    *,
    pos_tol: float = 0.02,
    rot_tol: float = 0.02,
    scale_tol: float = 1e-3,
    convention=DEFAULT_CONVENTION,
) -> list[list]:
    """Group placed references sharing the same origin and orientation (multi-part assemblies).

    Compares rotation matrices rather than raw Euler angles, so `0` and `2π` wraparound matches
    cleanly (e.g. a multi-part locker body + left/right door sharing one native origin).
    Only groups with at least 2 distinct members are returned.
    """
    transforms = [_ref_transform(r, convention) for r in refs]
    used = [False] * len(refs)
    groups: list[list] = []
    for i in range(len(refs)):
        if used[i]:
            continue
        ti = transforms[i]
        grp = [refs[i]]
        used[i] = True
        for j in range(i + 1, len(refs)):
            if used[j]:
                continue
            tj = transforms[j]
            if (
                abs(ti.scale - tj.scale) <= scale_tol
                and all(abs(a - b) <= pos_tol for a, b in zip(ti.position, tj.position))
                and all(
                    abs(ti.matrix[r][c] - tj.matrix[r][c]) <= rot_tol
                    for r in range(3) for c in range(3)
                )
            ):
                grp.append(refs[j])
                used[j] = True
        if len(grp) >= 2:
            groups.append(grp)
    return groups


def _xy_contained(inner: Box, outer: Box, margin: float = 0.08) -> bool:
    cx, cy = (inner.min[0] + inner.max[0]) / 2, (inner.min[1] + inner.max[1]) / 2
    return (outer.min[0] - margin <= cx <= outer.max[0] + margin
            and outer.min[1] - margin <= cy <= outer.max[1] + margin)


def extract_recipe(
    refs: list,
    anchor,
    *,
    name: str = '',
    radius: float = 1.2,
    z_range: tuple[float, float] = (-0.5, 2.5),
    carried_z_tol: float = 0.15,
    max_base_z: float | None = None,
    role_fn=None,
    bounds_fn=None,
    movable_roles=(),
    include_fn=None,
    variant: str = '',
    source: str = '',
    convention=DEFAULT_CONVENTION,
) -> Recipe:
    """Extract an exemplar assembly (anchor + nearby companions + carried items) as relative transforms.

    - `radius`: XY proximity around the anchor's world bounding box (or origin if no bounds).
    - `z_range`: `(min_dz, max_dz)` relative to anchor world `z`.
    - `max_base_z`: optional maximum base `z` relative to anchor `z` for unsupported pieces;
      items above `max_base_z` are only kept if they rest on another kept piece (`carried_by`),
      preventing floating wall/column fixtures from leaking into floor recipes.
    - `bounds_fn(ref) -> Box | None`: optional local OBND lookup (e.g. from a `LoadOrder`).
    - `role_fn(ref) -> str`: optional role classifier (e.g. `'seat'`, `'cart'`, `'monitor'`).
    """
    anchor_base = _ref_base(anchor)
    if anchor_base is None:
        raise ValueError('anchor reference has no FormKey base')
    anchor_t = _ref_transform(anchor, convention)
    anchor_local_b = bounds_fn(anchor) if bounds_fn else None
    anchor_wb = world_box(anchor_local_b, anchor_t)
    movable_set = set(movable_roles)

    selected: list[tuple[object, Transform, Box | None, Box]] = []
    # Anchor always comes first
    selected.append((anchor, anchor_t, anchor_local_b, anchor_wb))
    for r in refs:
        if r is anchor:
            continue
        if _ref_base(r) is None:
            continue
        if include_fn is not None and not include_fn(r):
            continue
        rt = _ref_transform(r, convention)
        dz = rt.position[2] - anchor_t.position[2]
        if dz < z_range[0] or dz > z_range[1]:
            continue
        lb = bounds_fn(r) if bounds_fn else None
        wb = world_box(lb, rt)
        # XY distance from anchor world box
        dx = max(0.0, anchor_wb.min[0] - wb.max[0], wb.min[0] - anchor_wb.max[0])
        dy = max(0.0, anchor_wb.min[1] - wb.max[1], wb.min[1] - anchor_wb.max[1])
        if math.hypot(dx, dy) <= radius:
            selected.append((r, rt, lb, wb))

    # Build unique piece IDs and compute anchor-local transforms & local-space boxes
    ids: list[str] = []
    counts: dict[str, int] = {}
    local_boxes: list[Box] = []
    rel_transforms: list[Transform] = []
    for idx, (r, rt, lb, _) in enumerate(selected):
        base_name = 'anchor' if idx == 0 else _ref_id(r, f'piece_{idx}')
        n = counts.get(base_name, 0)
        counts[base_name] = n + 1
        ids.append(base_name if n == 0 else f'{base_name}_{n}')
        rel = rt.relative_to(anchor_t)
        rel_transforms.append(rel)
        local_boxes.append(world_box(lb, rel))

    # Detect carried items: a piece resting on top of a lower piece whose XY footprint contains it
    carried_by: dict[int, int] = {}
    for i in range(1, len(selected)):
        bi = local_boxes[i]
        best_j, best_gap = None, carried_z_tol + 1.0
        for j in range(len(selected)):
            if i == j:
                continue
            bj = local_boxes[j]
            if abs(bi.min[2] - bj.max[2]) <= carried_z_tol:
                if _xy_contained(bi, bj) and (bj.max[2] - bj.min[2]) >= 0.05:
                    gap = abs(bi.min[2] - bj.max[2])
                    if gap < best_gap:
                        best_gap = gap
                        best_j = j
        if best_j is not None:
            carried_by[i] = best_j

    # Filter out floating pieces above max_base_z unless supported by a kept piece
    kept: set[int] = {0}
    for i in range(1, len(selected)):
        if max_base_z is None or local_boxes[i].min[2] <= max_base_z:
            kept.add(i)
    changed = True
    while changed:
        changed = False
        for i, sup in carried_by.items():
            if i not in kept and sup in kept:
                kept.add(i)
                changed = True

    pieces: list[RecipePiece] = []
    for i in sorted(kept):
        r, _, lb, _ = selected[i]
        role = role_fn(r) if role_fn else ('anchor' if i == 0 else '')
        sup_idx = carried_by.get(i)
        sup_id = ids[sup_idx] if sup_idx is not None and sup_idx in kept else None
        pieces.append(RecipePiece(
            id=ids[i],
            base=_ref_base(r),
            transform=rel_transforms[i],
            role=role,
            carried_by=sup_id,
            movable=(i > 0 and sup_id is None and role in movable_set),
            persistent=bool(getattr(r, 'persistent', False)),
            disabled=bool(getattr(r, 'disabled', False)),
            bounds=lb,
            tags=tuple(getattr(r, 'tags', ())),
        ))

    return Recipe(
        name=name or _ref_id(anchor, f'recipe_{anchor_base.local_id:06X}'),
        anchor_base=anchor_base,
        pieces=pieces,
        variant=variant,
        source=source,
    )


def _mirror_local_x(t: Transform) -> Transform:
    """Mirror a local transform across the YZ plane (negate X and mirror yaw/roll)."""
    px, py, pz = t.position
    rx, ry, rz = t.rotation
    return Transform((-px, py, pz), (rx, -ry, -rz), t.scale, t.convention)


def stamp_recipe(
    recipe: Recipe,
    at: Transform,
    *,
    prefix: str,
    jitter: dict[str, tuple[float, float, float]] | None = None,
    rng: random.Random | None = None,
    mirror_x: bool = False,
) -> SceneNode:
    """Stamp `recipe` at world transform `at`, returning a `SceneNode` group ready for `Scene.add`.

    - `jitter`: optional `{role: (max_dx, max_dy, max_dyaw_deg)}` applied to pieces whose `role`
      is in `jitter` (and `carried_by is None`). Any piece with `carried_by == piece.id` moves
      rigidly with its support so tabletop items never slide off!
    - `mirror_x`: reflects piece positions/orientations across the anchor's local X axis.
    """
    rng = rng if rng is not None else random.Random(0)
    jitter = jitter or {}

    base_local: dict[str, Transform] = {}
    for p in recipe.pieces:
        base_local[p.id] = _mirror_local_x(p.transform) if mirror_x else p.transform

    # Compute per-piece delta transform (applied to root piece and inherited by carried children)
    deltas: dict[str, Transform] = {}
    for p in recipe.pieces:
        if p.carried_by is None and p.role in jitter:
            mx, my, myaw = jitter[p.role]
            dx = rng.uniform(-mx, mx) if mx else 0.0
            dy = rng.uniform(-my, my) if my else 0.0
            dyaw = rng.uniform(-myaw, myaw) if myaw else 0.0
            deltas[p.id] = Transform.at(dx, dy, 0.0, yaw_deg=dyaw, convention=at.convention)

    by_id = {p.id: p for p in recipe.pieces}

    def _effective_local(pid: str, seen=frozenset()) -> Transform:
        loc = base_local[pid]
        p = by_id[pid]
        if p.carried_by and p.carried_by in by_id and p.carried_by not in seen:
            parent_orig = base_local[p.carried_by]
            parent_eff = _effective_local(p.carried_by, seen | {pid})
            rel_to_parent = loc.relative_to(parent_orig)
            return parent_eff.compose(rel_to_parent)
        delta = deltas.get(pid)
        if delta is not None:
            # Translate in anchor frame, rotate about the piece's own origin
            pos = (loc.position[0] + delta.position[0], loc.position[1] + delta.position[1], loc.position[2])
            rot = matrix_to_euler(mat_mul(delta.matrix, loc.matrix), loc.convention)
            return Transform(pos, rot, loc.scale, loc.convention)
        return loc

    group = SceneNode(prefix, None, at)
    for p in recipe.pieces:
        eff = _effective_local(p.id)
        tags = tuple(p.tags) + ((f'role:{p.role}',) if p.role else ())
        group.add(SceneNode(
            id=f'{prefix}/{p.id}',
            base=p.base,
            transform=eff,
            persistent=p.persistent,
            disabled=p.disabled,
            tags=tags,
        ))
    return group
