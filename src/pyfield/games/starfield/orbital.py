"""Starfield orbital space-cell and `PNDT` body-ID helpers (H12).

Star stations and orbital destinations use a unique interior-style space `CELL` (header bit `0x4`
set, referenced by name from `PNDT.DNAM`) and an orbital `PNDT` whose 12-byte `GNAM` stores
`(star_id, parent_body_id, body_id)`. Assigning a colliding `body_id` in the same star system
conflicts with other planets/stations in the load order.
"""
from __future__ import annotations

import struct

from ...core.formids import FormKey
from ...core.subrecords import Subrecord
from ...errors import PyFieldError
from ...scene.compile import NewInteriorCell, new_interior_cell


def _z(text: str) -> bytes:
    return text.encode('utf-8') + b'\0'


def scan_orbital_bodies(load_order, star_id: int) -> list[dict]:
    """Return every `PNDT` body entry `(star_id, parent_body_id, body_id)` in `star_id` across `load_order`."""
    found = []
    for plugin in load_order.plugins:
        for group in plugin.groups:
            if group.label_signature != 'PNDT':
                continue
            for node in group.records():
                gnam = next((f.data for f in node.fields if f.signature == 'GNAM' and len(f.data) == 12), None)
                if gnam is None:
                    continue
                s, parent, body = struct.unpack('<III', gnam)
                if s == star_id:
                    found.append({
                        'plugin': plugin.name,
                        'form_key': plugin.form_key(node.form_id),
                        'editor_id': node.editor_id or '',
                        'star_id': s,
                        'parent_body_id': parent,
                        'body_id': body,
                    })
    return found


def next_free_body_id(load_order, star_id: int) -> int:
    """Highest occupied `body_id` in `star_id` plus one (or 1 if none exist)."""
    bodies = scan_orbital_bodies(load_order, star_id)
    return max((b['body_id'] for b in bodies), default=0) + 1


def build_orbital_space_cell(tx, load_order, editor_id: str, template_cell: FormKey,
                             location, *, local_id: int | None = None):
    """Create a unique orbital space `CELL` (flag `0x4` preserved) wired to `location` (`XLCN`)."""
    plugin = tx.plugin
    key = tx.allocator.allocate(local_id) if local_id is not None else None
    node = new_interior_cell(tx, NewInteriorCell(editor_id, template_cell, unique=True), load_order, key)
    loc_key = location.form_key if hasattr(location, 'form_key') else location
    node.set_field('XLCN', struct.pack('<I', plugin.codec.encode(loc_key)))
    return plugin.typed(node)


def build_orbital_planet_data(tx, load_order, template_pndt: FormKey, editor_id: str,
                              display_name: str, orbital_name: str, space_cell_edid: str,
                              star_id: int, parent_body_id: int, body_id: int | None = None,
                              orbital_radius: float | None = None, *, local_id: int | None = None):
    """Clone an orbital `PNDT` template and bind its space cell (`DNAM`), body IDs (`GNAM`),
    and optional orbital radius (`ENAM` offsets 0, 8, 40).

    If `body_id` is omitted, chooses `next_free_body_id(load_order, star_id)` to avoid collisions.
    """
    tpl = load_order.resolve(template_pndt)
    if tpl is None or tpl.signature != 'PNDT':
        raise PyFieldError(f'template {template_pndt} is not a PNDT record')
    if body_id is None:
        body_id = next_free_body_id(load_order, star_id)
    orbit = tx.clone_record(tpl, editor_id, local_id=local_id, load_order=load_order)
    node = orbit.node
    node.set_field('FULL', _z(display_name))
    node.set_field('ANAM', _z(orbital_name))
    cell_z = _z(space_cell_edid)
    node.set_field('DNAM', struct.pack('<I', len(cell_z)) + cell_z + b'\x01')
    gnam_bytes = struct.pack('<III', star_id, parent_body_id, body_id)
    node.fields = [
        Subrecord('GNAM', gnam_bytes) if f.signature == 'GNAM' and len(f.data) == 12 else f
        for f in node.fields
    ]
    if orbital_radius is not None:
        enam = node.get('ENAM')
        if enam is None or len(enam.data) < 48:
            raise PyFieldError(f'template PNDT {template_pndt} lacks 48+ byte ENAM for orbital_radius')
        buf = bytearray(enam.data)
        for off in (0, 8, 40):
            struct.pack_into('<d', buf, off, float(orbital_radius))
        node.set_field('ENAM', bytes(buf))
    return orbit
