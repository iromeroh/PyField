"""Starfield door teleport (`XTEL`) linking and audit helpers (H04).

A Starfield `REFR.XTEL` subrecord is 36 bytes:
    u32 destination_door_form_id, 3*f32 landing_position (m), 3*f32 landing_rotation (rad),
    u32 flags, u32 transition_form_id (optional).
Both endpoints must be persistent references (`flags & 0x400`).
"""
from __future__ import annotations

from dataclasses import dataclass

from ...core.formids import FormKey, Unresolved
from ...errors import PyFieldError

PERSISTENT_FLAG = 0x400
RELATIVE_COORDS_FLAG = 0x04


@dataclass
class DoorIssue:
    source: FormKey
    code: str
    message: str
    destination: FormKey | Unresolved | None = None


def _as_view(plugin, ref):
    if hasattr(ref, 'node'):
        return ref
    if isinstance(ref, FormKey):
        node = plugin.get(ref)
        if node is None:
            raise PyFieldError(f'door reference {ref} not found in {plugin.name}')
        return plugin.typed(node)
    return plugin.typed(ref)


def link_door(plugin, source_ref, dest_ref, landing_position, landing_rotation=(0.0, 0.0, 0.0), *,
              flags: int = 0, transition: FormKey | None = None):
    """Set `XTEL` on `source_ref` pointing to `dest_ref` with absolute landing coordinates."""
    src = _as_view(plugin, source_ref)
    dst_key = dest_ref.form_key if hasattr(dest_ref, 'form_key') else (
        dest_ref if isinstance(dest_ref, FormKey) else plugin.form_key(dest_ref.form_id))
    if src.signature != 'REFR':
        raise PyFieldError(f'expected REFR door, got {src.signature}')
    if src.form_key == dst_key:
        raise PyFieldError(f'door {src.form_key} cannot teleport to itself')
    if not (src.node.flags & PERSISTENT_FLAG):
        raise PyFieldError(f'door {src.form_key} must be persistent (flag 0x400) for XTEL linking')
    codec = src.schema.member('teleport').codec
    px, py, pz = landing_position
    rx, ry, rz = landing_rotation
    src.teleport = codec.make(
        destination=dst_key,
        position={'x': float(px), 'y': float(py), 'z': float(pz)},
        rotation={'x': float(rx), 'y': float(ry), 'z': float(rz)},
        flags=flags,
        transition=transition,
    )
    return src


def link_door_pair(plugin, door_a, landing_at_a, door_b, landing_at_b, *,
                   rot_a=(0.0, 0.0, 0.0), rot_b=(0.0, 0.0, 0.0),
                   flags: int = 0, transition: FormKey | None = None):
    """Wire a reciprocal door teleport pair (`door_a` <-> `door_b`).

    Activating `door_a` lands the actor at `landing_at_b`/`rot_b` beside `door_b`, and
    activating `door_b` lands at `landing_at_a`/`rot_a` beside `door_a`.
    """
    va = _as_view(plugin, door_a)
    vb = _as_view(plugin, door_b)
    if va.form_key == vb.form_key:
        raise PyFieldError(f'reciprocal door pair requires two distinct doors (both are {va.form_key})')
    link_door(plugin, va, vb, landing_at_b, rot_b, flags=flags, transition=transition)
    link_door(plugin, vb, va, landing_at_a, rot_a, flags=flags, transition=transition)
    return va, vb


def audit_door_links(plugin, load_order=None, *, floor_check=None) -> list[DoorIssue]:
    """Audit every `REFR` with `XTEL` in `plugin` for self-links, one-way links, missing targets,
    non-persistent endpoints, and optional `floor_check(cell_key, landing_xyz) -> bool`."""
    issues: list[DoorIssue] = []

    def resolve(key):
        if load_order is not None:
            return load_order.resolve(key)
        node = plugin.get(key)
        return plugin.typed(node) if node is not None else None

    for ref in plugin.typed_records('REFR'):
        tp = ref.teleport
        if tp is None:
            continue
        src_key = ref.form_key
        dst_key = tp.destination
        if not (ref.node.flags & PERSISTENT_FLAG):
            issues.append(DoorIssue(src_key, 'door.not_persistent',
                                    f'{src_key} carries XTEL without persistent flag 0x400', dst_key))
        if dst_key is None or isinstance(dst_key, Unresolved):
            issues.append(DoorIssue(src_key, 'door.unresolved_destination',
                                    f'{src_key} XTEL destination is unresolved: {dst_key}', dst_key))
            continue
        if dst_key == src_key:
            issues.append(DoorIssue(src_key, 'door.self_link', f'{src_key} teleports to itself', dst_key))
            continue
        dst = resolve(dst_key)
        if dst is None:
            issues.append(DoorIssue(src_key, 'door.missing_destination',
                                    f'{src_key} destination {dst_key} not found', dst_key))
            continue
        if dst.signature != 'REFR':
            issues.append(DoorIssue(src_key, 'door.wrong_destination_type',
                                    f'{src_key} destination {dst_key} is {dst.signature}, not REFR', dst_key))
            continue
        if not (dst.node.flags & PERSISTENT_FLAG):
            issues.append(DoorIssue(src_key, 'door.destination_not_persistent',
                                    f'{src_key} destination {dst_key} is not persistent', dst_key))
        back = dst.teleport
        if back is None or back.destination != src_key:
            issues.append(DoorIssue(src_key, 'door.one_way',
                                    f'{src_key} -> {dst_key} has no reciprocal XTEL back to {src_key}', dst_key))
        if floor_check is not None:
            cell_key = None
            if load_order is not None:
                cont = load_order.container_of(dst)
                if cont is not None:
                    cell_key = cont[1]
            pos = (tp.position.x, tp.position.y, tp.position.z)
            if not floor_check(cell_key, pos):
                issues.append(DoorIssue(src_key, 'door.landing_off_floor',
                                        f'{src_key} landing {pos} failed walkable floor check', dst_key))
    return issues
