"""High-level Starfield record builders: quests, dialogue topics, terminals, messages, gameplay options,
and holding cells with hidden terminals.

All builders write into a `Transaction` using PyField's core authoring primitives (pinned `local_id`,
`new_child_record`, `clone_record`) and verified Starfield subrecord layouts.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import struct

from ...core.formids import FormKey
from ...core.subrecords import Subrecord
from ...errors import PyFieldError
from ...scene.compile import NewInteriorCell, new_interior_cell
from ..vmad import Vmad
from .conditions import Condition


def _z(text: str) -> bytes:
    return text.encode('utf-8') + b'\0'


def _u32(value: int) -> bytes:
    return struct.pack('<I', value)


def _encode_form(plugin, value) -> int:
    if value is None:
        return 0
    if isinstance(value, int):
        return value
    if hasattr(value, 'form_key'):
        return plugin.codec.encode(value.form_key)
    if isinstance(value, FormKey):
        return plugin.codec.encode(value)
    return plugin.codec.encode(FormKey.parse(str(value)))


def _encode_vmad(vmad) -> bytes:
    if isinstance(vmad, Vmad):
        return vmad.encode()
    return bytes(vmad)


def _encode_cond(c) -> Subrecord:
    if isinstance(c, Subrecord):
        return c
    if isinstance(c, Condition):
        return Subrecord('CTDA', c.encode())
    return Subrecord('CTDA', bytes(c))


# -- quests & aliases (QUST) ----------------------------------------------------------------------

def ref_alias_fields(plugin, index: int, name: str, flags: int = 0x02, *,
                     fill_alias: int | None = None, ref_type=None, packages=(),
                     voice_type=0) -> list[Subrecord]:
    """Reference alias subrecords (`ALST` .. `ALED`) for a `QUST` record."""
    out = [
        Subrecord('ALST', _u32(index)),
        Subrecord('ALID', _z(name)),
        Subrecord('FNAM', _u32(flags)),
        Subrecord('ALFG', _u32(0)),
    ]
    if fill_alias is not None:
        out.append(Subrecord('ALFA', _u32(fill_alias)))
    if ref_type is not None:
        out.append(Subrecord('ALRT', _u32(_encode_form(plugin, ref_type))))
    for pkg in packages:
        out.append(Subrecord('ALPC', _u32(_encode_form(plugin, pkg))))
    out.append(Subrecord('VTCK', _u32(_encode_form(plugin, voice_type))))
    out.append(Subrecord('ALED', b''))
    return out


def location_alias_fields(plugin, index: int, name: str, flags: int = 0x02, *,
                          from_ref_alias: int, keyword) -> list[Subrecord]:
    """Location alias subrecords (`ALLS` .. `ALED`) filled from a reference alias + keyword."""
    return [
        Subrecord('ALLS', _u32(index)),
        Subrecord('ALID', _z(name)),
        Subrecord('FNAM', _u32(flags)),
        Subrecord('ALFG', _u32(0)),
        Subrecord('ALFA', _u32(from_ref_alias)),
        Subrecord('KNAM', _u32(_encode_form(plugin, keyword))),
        Subrecord('ALED', b''),
    ]


def quest_objective_fields(index: int, text: str, targets=(), flags: int = 0) -> list[Subrecord]:
    """Quest objective subrecords (`QOBJ`/`FNAM`/`NNAM`/`QSTA`...). `targets` are alias indices."""
    out = [
        Subrecord('QOBJ', struct.pack('<H', index)),
        Subrecord('FNAM', _u32(flags)),
        Subrecord('NNAM', _z(text)),
    ]
    for alias in targets:
        out.append(Subrecord('QSTA', struct.pack('<iII', int(alias), 0, 0)))
    return out


def build_quest(tx, editor_id: str, name: str = '', *, local_id: int | None = None, flags: int = 0,
                quest_flags: int = 0x0111, priority: int = 60, quest_type=None,
                vmad=None, objectives=(), aliases=()):
    """Create a `QUST` record with optional VMAD, objectives, and aliases."""
    plugin = tx.plugin
    rec = tx.new_record('QUST', editor_id, flags=flags, local_id=local_id)
    fields = [rec.node.fields[0]]
    if vmad is not None:
        fields.append(Subrecord('VMAD', _encode_vmad(vmad)))
    if name:
        fields.append(Subrecord('FULL', _z(name)))
    fields.append(Subrecord('DNAM', struct.pack('<IB7x', quest_flags, priority)))
    if quest_type is not None:
        fields.append(Subrecord('QTYP', _u32(_encode_form(plugin, quest_type))))
    fields.append(Subrecord('NEXT', b''))
    for obj in objectives:
        fields.extend(obj)
    fields.append(Subrecord('ANAM', _u32(len(aliases))))
    for al in aliases:
        fields.extend(al)
    rec.node.fields = fields
    return rec


# -- dialogue (DIAL + INFO kind-7 child group) ----------------------------------------------------

@dataclass
class InfoSpec:
    editor_id: str | None
    text: str
    local_id: int | None = None
    conditions: list = field(default_factory=list)
    vmad: object = None
    enam_flags: int = 0x1000
    response_seconds: float | None = None
    media_id: int | None = None          # TRDA media FormID (defaults to INFO's own FormID when response_seconds set)
    notes: str = ''


def build_topic(tx, editor_id: str, quest, infos: list[InfoSpec], *, local_id: int | None = None,
                priority: float = 50.0, data: bytes = b'\x00\x02\x11\x00', subtype: bytes = b'SCEN'):
    """Create a `DIAL` record and all its `INFO` children in its kind-7 topic child group."""
    plugin = tx.plugin
    dial = tx.new_record('DIAL', editor_id, local_id=local_id)
    created_infos = []
    for spec in infos:
        info = tx.new_child_record(dial, 'INFO', spec.editor_id, kind=7, local_id=spec.local_id)
        fields = list(info.node.fields)
        if spec.vmad is not None:
            fields.append(Subrecord('VMAD', _encode_vmad(spec.vmad)))
        fields.append(Subrecord('ENAM', struct.pack('<HH', spec.enam_flags, 0)))
        if spec.response_seconds is not None:
            mid = info.node.form_id if spec.media_id is None else _encode_form(plugin, spec.media_id)
            fields.append(Subrecord('TRDA', struct.pack('<IIf', 0xFFFFFFFF, mid, -1.0)))
            fields.append(Subrecord('TROT', _u32(0) + struct.pack('<f', float(spec.response_seconds))))
        else:
            mid = 0 if spec.media_id is None else _encode_form(plugin, spec.media_id)
            fields.append(Subrecord('TRDA', struct.pack('<IIf', 0xFFFFFFFF, mid, 0.0)))
        fields += [
            Subrecord('NAM1', _z(spec.text)),
            Subrecord('NAM2', _z(spec.notes)),
            Subrecord('NAM3', b'\0'),
            Subrecord('NAM4', b'\0'),
        ]
        for c in spec.conditions:
            fields.append(_encode_cond(c))
        fields += [Subrecord('NAM0', b'\0'), Subrecord('INAM', _u32(1))]
        info.node.fields = fields
        created_infos.append(info)
    dial_fields = [
        dial.node.fields[0],
        Subrecord('PNAM', struct.pack('<f', float(priority))),
        Subrecord('QNAM', _u32(_encode_form(plugin, quest))),
        Subrecord('DATA', bytes(data)),
        Subrecord('SNAM', bytes(subtype)),
        Subrecord('TIFL', b''.join(_u32(i.node.form_id) for i in created_infos)),
        Subrecord('TIFC', _u32(len(created_infos))),
    ]
    dial.node.fields = dial_fields
    return dial, created_infos


# -- terminal menus (TMLM) & messages (MESG) ------------------------------------------------------

@dataclass
class MenuItem:
    label: str
    item_id: int
    submenu: object = None               # FormKey / TypedRecord / raw FormID of target TMLM
    short_text: str | None = None
    kind: int | None = None              # 0 action/display text, 1 submenu, 2 return to top, 3 back
    flags: int | None = None
    conditions: list = field(default_factory=list)
    display_text: str | None = None      # optional UNAM text shown when kind=0 item runs


def back_menu_item(label: str = 'Back', item_id: int = 0) -> MenuItem:
    return MenuItem(label=label, item_id=item_id, submenu=None, short_text='', kind=3, flags=0)


def build_terminal_menu(tx, editor_id: str, title: str, body: str, items: list[MenuItem], *,
                        local_id: int | None = None, vmad=None, style: str = 'kiosk',
                        button_style: int | None = None, header_text: str = ''):
    """Create a `TMLM` record in `'kiosk'` (Bolero/PairScenes) or `'folder'` (Liners/TSP) layout."""
    plugin = tx.plugin
    if style == 'kiosk':
        tmvt, snam, default_dnam, default_pad = 1, 1, 2, 0xABAB
    elif style == 'folder':
        tmvt, snam, default_dnam, default_pad = 0, 0, 1, 0
    else:
        raise PyFieldError(f'unknown terminal menu style {style!r} (expected "kiosk" or "folder")')
    dnam = default_dnam if button_style is None else button_style
    rec = tx.new_record('TMLM', editor_id, local_id=local_id)
    fields = [rec.node.fields[0]]
    if vmad is not None:
        fields.append(Subrecord('VMAD', _encode_vmad(vmad)))
    fields += [
        Subrecord('FULL', _z(title)),
        Subrecord('TMVT', _u32(tmvt)),
        Subrecord('DNAM', bytes([dnam])),
        Subrecord('SNAM', _u32(snam)),
        Subrecord('INAM', _z(header_text)),
        Subrecord('BSIZ', _u32(1)),
        Subrecord('BTXT', _z(body)),
        Subrecord('TPLT', bytes([0])),
        Subrecord('ISIZ', _u32(len(items))),
    ]
    for it in items:
        kind = it.kind if it.kind is not None else (1 if it.submenu is not None or style == 'kiosk' else 2)
        flags = it.flags if it.flags is not None else (
            0x0C if style == 'kiosk' and kind != 3 else (0x08 if it.submenu is not None else 0))
        short = it.short_text if it.short_text is not None else ('' if style == 'kiosk' else it.label)
        fields += [
            Subrecord('ITXT', _z(it.label)),
            Subrecord('ISTX', _z(short)),
            Subrecord('ISET', struct.pack('<HHI', kind, default_pad, flags)),
            Subrecord('ITID', struct.pack('<H', it.item_id)),
        ]
        if it.submenu is not None:
            fields.append(Subrecord('TNAM', _u32(_encode_form(plugin, it.submenu))))
        if it.display_text is not None:
            fields.append(Subrecord('UNAM', _z(it.display_text)))
        for c in it.conditions:
            fields.append(_encode_cond(c))
    rec.node.fields = fields
    return rec


def build_message(tx, editor_id: str, title: str = '', text: str = '', buttons=(), *,
                  local_id: int | None = None, flags: int = 1, cancel_index: int = 0xFFFFFFFF):
    """Create a non-localized `MESG` record (message box or terminal dashboard token)."""
    rec = tx.new_record('MESG', editor_id, local_id=local_id)
    fields = [
        rec.node.fields[0],
        Subrecord('DESC', _z(text)),
        Subrecord('FULL', _z(title)),
        Subrecord('INAM', _u32(0)),
        Subrecord('DNAM', _u32(flags)),
        Subrecord('BNAM', _u32(cancel_index)),
    ]
    for b in buttons:
        fields.append(Subrecord('ITXT', _z(b)))
    rec.node.fields = fields
    return rec


# -- gameplay options (GPOF / GPOG) ---------------------------------------------------------------

def build_gameplay_option(tx, editor_id: str, label: str, description: str = '', values=(), *,
                          default: float = 0.0, local_id: int | None = None, option_type: int = 1):
    """Create a `GPOF` gameplay option record. `values` is `[(value_label, value_desc), ...]`."""
    rec = tx.new_record('GPOF', editor_id, local_id=local_id)
    fields = [
        rec.node.fields[0],
        Subrecord('NNAM', _z(label)),
        Subrecord('DNAM', _z(description)),
        Subrecord('TNAM', bytes([option_type])),
        Subrecord('VNAM', struct.pack('<f', float(default))),
        Subrecord('WNAM', struct.pack('<f', float(default))),
        Subrecord('GPOD', struct.pack('<fff', 0.0, float(max(len(values) - 1, 1)), 1.0)),
    ]
    for i, item in enumerate(values):
        vlabel, vdesc = item if len(item) == 2 else (item[0], '')
        fields += [
            Subrecord('VOVS', _z(vdesc)),
            Subrecord('VORV', struct.pack('<f', float(i))),
            Subrecord('RESN', _z(vlabel)),
            Subrecord('VORN', struct.pack('<f', 0.0)),
        ]
    rec.node.fields = fields
    return rec


def build_gameplay_option_group(tx, editor_id: str, label: str, entries, *,
                                is_root: bool = False, local_id: int | None = None):
    """Create a `GPOG` gameplay option group referencing `GPOF` options or nested `GPOG` groups."""
    plugin = tx.plugin
    rec = tx.new_record('GPOG', editor_id, local_id=local_id)
    rec.node.fields = [
        rec.node.fields[0],
        Subrecord('NNAM', _z(label)),
        Subrecord('BNAM', bytes([1 if is_root else 0])),
        Subrecord('GOGL', b''.join(_u32(_encode_form(plugin, e)) for e in entries)),
    ]
    return rec


# -- holding cell with persistent hidden terminal -------------------------------------------------

CRIME_GOLD_HOLDING_CELL = FormKey('Starfield.esm', 0x09380A)


def build_holding_cell_terminal(tx, load_order, cell_editor_id: str, terminal_base, *,
                                cell_name: str | None = None, ref_editor_id: str | None = None,
                                template_cell: FormKey = CRIME_GOLD_HOLDING_CELL,
                                cell_local_id: int | None = None, ref_local_id: int | None = None,
                                position=(0.0, 0.0, 0.0)):
    """Create a private interior holding cell with one persistent `REFR` of `terminal_base`.

    Replaces the repeated throwaway-plugin and post-commit byte-splicing patterns used to activate a
    hidden terminal menu from anywhere via Papyrus. Returns `(cell_view, terminal_ref_view)`.
    """
    plugin = tx.plugin
    cell_key = tx.allocator.allocate(cell_local_id) if cell_local_id is not None else None
    cell_node = new_interior_cell(
        tx, NewInteriorCell(cell_editor_id, template_cell, name=cell_name), load_order, cell_key)
    cell_view = plugin.typed(cell_node)
    base_key = terminal_base.form_key if hasattr(terminal_base, 'form_key') else terminal_base
    ref = tx.new_child_record(cell_view, 'REFR', ref_editor_id, flags=0x400,
                              kind=6, subkind=8, local_id=ref_local_id)
    ref.base = base_key
    px, py, pz = position
    ref.placement = ref.schema.member('placement').codec.make(
        position={'x': float(px), 'y': float(py), 'z': float(pz)},
        rotation={'x': 0.0, 'y': 0.0, 'z': 0.0},
    )
    return cell_view, ref
