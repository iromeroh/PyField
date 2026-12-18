"""Starfield Pack-In expansion, cell discovery, and asset classification.

Supports copying, inspecting, and synthesizing from authored Starfield cells and Pack-Ins:

- `expand_packin`: recursively resolves a `PKIN` record's prefab cell (`CNAM`) into world-placed
  references with composed transforms, provenance chains, and cycle protection.
- `expand_cell`: collects a cell's direct references and expands nested `PKIN`s while skipping
  pack-ins whose spawned children are already baked into the cell (`XPCS` subrecord).
- `cell_to_blueprint`: turns any authored cell (including expanded pack-ins) into a reusable
  `Blueprint` ready for `Scene.instantiate`, `extract_recipe`, or `compile_scene`.
- `find_cells_using`: ranks cells across a load order by placements of target base objects.
- `classify_asset`: inspects a base record (`OBND`, `MODL`, keywords, scripts) to separate visible
  geometry from invisible markers/helpers (`Markers/FurnitureMarkers` vs `*_NoMarkers` geometry).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
import struct

from ...core.formids import FormKey
from ...scene.capture import cell_references
from ...scene.graph import Blueprint, Link, SceneNode
from ...scene.spatial import Box, local_bounds
from ...scene.transform import Transform

CONVENTION = ('xyz', -1)

_HELPER_MODEL_RE = re.compile(
    r'(?i)(?:^|[/\\])markers[/\\]|furnituremarkers[/\\]|(?:^|[/\\])editor(?:marker|helper)',
)
_NO_MARKERS_RE = re.compile(r'(?i)_?nomarkers\b')
_HELPER_EDID_RE = re.compile(
    r'(?i)(?:^xmarker|marker(?:heading|idle|sit|sleep|stand|link|landing|docking)?$|'
    r'_?trigger(?:box|volume)?$|^default(?:blank|empty)trigger|^collision(?:box|plane))'
)
_INTERACTIVE_SIGS = frozenset({'FURN', 'DOOR', 'CONT', 'TERM', 'ACTI', 'TACT'})
_HELPER_SIGS = frozenset({'LIGH', 'SOUN', 'SECH', 'ASPC', 'IDLM', 'BNDS', 'TXST', 'PDCL'})


@dataclass(frozen=True)
class AssetInfo:
    """Structural classification of a Starfield base record for copying and furnishing."""
    form_key: FormKey
    signature: str
    editor_id: str
    model: str
    bounds: Box | None
    is_helper: bool
    is_marker: bool
    is_interactive: bool
    has_geometry: bool
    has_scripts: bool
    keywords: tuple[FormKey, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExpandedRef:
    """One placed reference resulting from direct cell placement or recursive PKIN expansion."""
    base: FormKey
    transform: Transform
    source_ref: FormKey | None = None
    packin_chain: tuple[FormKey, ...] = ()
    persistent: bool = False
    disabled: bool = False
    editor_id: str = ''
    base_signature: str = ''
    base_editor_id: str = ''
    links: tuple[Link, ...] = ()
    enable_parent: str | None = None


@dataclass(frozen=True)
class CellMatch:
    """Result row from `find_cells_using`."""
    cell: FormKey
    editor_id: str
    total_hits: int
    matched_bases: dict[FormKey, int] = field(default_factory=dict)


def _read_model_path(view) -> str:
    modl = getattr(view, 'model', None)
    if isinstance(modl, str) and modl:
        return modl
    f = view.node.get('MODL')
    if f is not None and f.data:
        return f.data.rstrip(b'\x00').decode('utf-8', errors='replace')
    return ''


def _read_keywords(view) -> tuple[FormKey, ...]:
    kws = getattr(view, 'keywords', None)
    if kws is not None:
        return tuple(k for k in kws if isinstance(k, FormKey))
    f = view.node.get('KWDA')
    if f is not None and len(f.data) >= 4:
        out = []
        for off in range(0, len(f.data) - (len(f.data) % 4), 4):
            key = view.plugin.codec.try_decode(struct.unpack_from('<I', f.data, off)[0])
            if isinstance(key, FormKey):
                out.append(key)
        return tuple(out)
    return ()


def _zero_bounds(box: Box | None) -> bool:
    if box is None:
        return True
    return all(abs(box.max[i] - box.min[i]) < 1e-5 for i in range(3))


def classify_asset(view) -> AssetInfo:
    """Classify a base record view using signature, OBND, MODL path, keywords, and scripts.

    Carefully checks model path as well as EditorID: furniture pointing into
    `Markers/FurnitureMarkers` is flagged as an invisible marker even with an ordinary name,
    while `*_NoMarkers` furniture keeps visible geometry and is not treated as a helper.
    """
    sig = view.signature
    edid = view.editor_id or ''
    model = _read_model_path(view)
    bounds = local_bounds(view)
    zero_obnd = _zero_bounds(bounds)
    has_scripts = view.node.get('VMAD') is not None
    keywords = _read_keywords(view)
    notes: list[str] = []

    model_is_marker = bool(model and _HELPER_MODEL_RE.search(model))
    no_markers_name = bool(_NO_MARKERS_RE.search(edid))
    edid_is_helper = (not no_markers_name) and bool(_HELPER_EDID_RE.search(edid))

    is_marker = model_is_marker or edid_is_helper or (sig == 'FURN' and zero_obnd and not model)
    is_helper = is_marker or sig in _HELPER_SIGS
    has_geometry = bool(model) and not model_is_marker and sig not in ('LIGH', 'SOUN', 'SECH', 'ASPC', 'PDCL')
    if sig == 'PKIN':
        has_geometry = False
        is_helper = False
        notes.append('packin_container')
    if zero_obnd and has_geometry:
        notes.append('zero_obnd_with_model')
    if model_is_marker:
        notes.append('marker_model_path')
    if no_markers_name:
        notes.append('no_markers_geometry')

    return AssetInfo(
        form_key=view.form_key,
        signature=sig,
        editor_id=edid,
        model=model,
        bounds=bounds,
        is_helper=is_helper,
        is_marker=is_marker,
        is_interactive=sig in _INTERACTIVE_SIGS and not is_marker,
        has_geometry=has_geometry,
        has_scripts=has_scripts,
        keywords=keywords,
        notes=tuple(notes),
    )


def _packin_cell(load_order, pkin_key: FormKey) -> FormKey | None:
    view = load_order.resolve(pkin_key)
    if view is None or view.signature != 'PKIN':
        return None
    cnam = view.node.get('CNAM')
    if cnam is None or len(cnam.data) < 4:
        return None
    key = view.plugin.codec.try_decode(struct.unpack_from('<I', cnam.data, 0)[0])
    return key if isinstance(key, FormKey) else None


def _ref_transform(ref, convention=CONVENTION) -> Transform:
    p = ref.placement
    if p is None:
        return Transform(convention=convention)
    return Transform(
        (p.position.x, p.position.y, p.position.z),
        (p.rotation.x, p.rotation.y, p.rotation.z),
        ref.scale if ref.scale is not None else 1.0,
        convention,
    )


def _ref_source_packin(ref) -> FormKey | None:
    xpcs = ref.node.get('XPCS')
    if xpcs is None or len(xpcs.data) < 4:
        return None
    key = ref.plugin.codec.try_decode(struct.unpack_from('<I', xpcs.data, 0)[0])
    return key if isinstance(key, FormKey) else None


def _expand_refs(
    load_order,
    refs: list,
    parent_transform: Transform,
    packin_chain: tuple[FormKey, ...],
    *,
    expand_packins: bool,
    baked_packins: set[FormKey],
    include_disabled: bool,
    max_depth: int,
    convention: tuple,
    out: list[ExpandedRef],
) -> None:
    for ref in refs:
        disabled = bool(ref.header_flags & 0x800)
        if disabled and not include_disabled:
            continue
        base = ref.base
        if not isinstance(base, FormKey):
            continue
        world = parent_transform.compose(_ref_transform(ref, convention))
        base_view = load_order.resolve(base)
        base_sig = base_view.signature if base_view is not None else ''
        base_edid = (base_view.editor_id or '') if base_view is not None else ''

        if expand_packins and base_sig == 'PKIN':
            if base in baked_packins:
                continue
            if base in packin_chain or len(packin_chain) >= max_depth:
                continue
            pkin_cell = _packin_cell(load_order, base)
            if pkin_cell is None:
                continue
            inner = cell_references(load_order, pkin_cell)
            _expand_refs(
                load_order, inner, world, packin_chain + (base,),
                expand_packins=True, baked_packins=set(),
                include_disabled=include_disabled, max_depth=max_depth,
                convention=convention, out=out,
            )
            continue

        links = []
        for lr in getattr(ref, 'linked_refs', ()):
            if isinstance(lr.reference, FormKey):
                kw = lr.keyword if isinstance(lr.keyword, FormKey) else None
                links.append(Link(str(lr.reference), kw))
        ep = getattr(ref, 'enable_parent', None)
        ep_str = str(ep.reference) if ep is not None and isinstance(ep.reference, FormKey) else None

        out.append(ExpandedRef(
            base=base,
            transform=world,
            source_ref=ref.form_key,
            packin_chain=packin_chain,
            persistent=bool(ref.header_flags & 0x400),
            disabled=disabled,
            editor_id=ref.editor_id or '',
            base_signature=base_sig,
            base_editor_id=base_edid,
            links=tuple(links),
            enable_parent=ep_str,
        ))


def expand_packin(
    load_order,
    pkin_key: FormKey,
    *,
    transform: Transform | None = None,
    max_depth: int = 8,
    include_disabled: bool = False,
) -> list[ExpandedRef]:
    """Recursively expand a `PKIN` record into world-placed `ExpandedRef` items."""
    convention = load_order.plugins[0].adapter.rotation_convention
    root = transform or Transform(convention=convention)
    cell = _packin_cell(load_order, pkin_key)
    if cell is None:
        return []
    out: list[ExpandedRef] = []
    _expand_refs(
        load_order, cell_references(load_order, cell), root, (pkin_key,),
        expand_packins=True, baked_packins=set(),
        include_disabled=include_disabled, max_depth=max_depth,
        convention=convention, out=out,
    )
    return out


def expand_cell(
    load_order,
    cell_key: FormKey,
    *,
    expand_packins: bool = True,
    skip_baked: bool = True,
    include_disabled: bool = False,
    max_depth: int = 8,
) -> list[ExpandedRef]:
    """Collect a cell's placed references, optionally expanding nested `PKIN`s.

    When `skip_baked=True`, any `PKIN` whose FormKey already appears in a cell reference's
    `XPCS` (Source Pack-In) subrecord is not expanded a second time, avoiding duplicate spawns.
    """
    convention = load_order.plugins[0].adapter.rotation_convention
    refs = cell_references(load_order, cell_key)
    baked: set[FormKey] = set()
    if skip_baked:
        for r in refs:
            src = _ref_source_packin(r)
            if src is not None:
                baked.add(src)
    out: list[ExpandedRef] = []
    _expand_refs(
        load_order, refs, Transform(convention=convention), (),
        expand_packins=expand_packins, baked_packins=baked,
        include_disabled=include_disabled, max_depth=max_depth,
        convention=convention, out=out,
    )
    return out


def cell_to_blueprint(
    load_order,
    cell_key: FormKey,
    *,
    anchor: Transform | None = None,
    expand_packins: bool = True,
    skip_baked: bool = True,
    include_helpers: bool = False,
    include_disabled: bool = False,
    include=None,
    name: str | None = None,
) -> Blueprint:
    """Export an authored cell (with optional recursive PKIN expansion) as a reusable `Blueprint`.

    Allows copying and recipe extraction directly from vanilla or mod cells without needing
    an in-game runtime capture.
    """
    convention = load_order.plugins[0].adapter.rotation_convention
    anchor = anchor or Transform(convention=convention)
    expanded = expand_cell(
        load_order, cell_key,
        expand_packins=expand_packins,
        skip_baked=skip_baked,
        include_disabled=include_disabled,
    )
    cls_cache: dict[FormKey, AssetInfo | None] = {}

    def _info(base: FormKey) -> AssetInfo | None:
        if base not in cls_cache:
            v = load_order.resolve(base)
            cls_cache[base] = classify_asset(v) if v is not None else None
        return cls_cache[base]

    nodes: list[SceneNode] = []
    counts: dict[str, int] = {}
    for item in expanded:
        if not include_helpers:
            info = _info(item.base)
            if info is not None and info.is_helper:
                continue
        if include is not None and not include(item):
            continue
        base_id = (
            item.editor_id
            or (f'ref_{item.source_ref.local_id:06X}' if item.source_ref and not item.packin_chain else '')
            or item.base_editor_id
            or f'base_{item.base.local_id:06X}'
        ).replace(':', '_')
        if item.packin_chain:
            base_id = f'pkin_{item.packin_chain[-1].local_id:06X}_{base_id}'
        n = counts.get(base_id, 0)
        counts[base_id] = n + 1
        nid = base_id if n == 0 else f'{base_id}_{n}'
        local = item.transform.relative_to(anchor)
        tags = tuple(
            [*(f'src:{item.source_ref}' for _ in (0,) if item.source_ref is not None),
             *(f'pkin:{pk}' for pk in item.packin_chain)]
        )
        nodes.append(SceneNode(
            id=nid,
            base=item.base,
            transform=local,
            persistent=item.persistent,
            disabled=item.disabled,
            links=list(item.links),
            enable_parent=item.enable_parent,
            tags=tags,
        ))
    return Blueprint(
        name or f'cell_{cell_key.local_id:06X}',
        nodes,
        description=f'{len(nodes)} references exported from cell {cell_key} (expand_packins={expand_packins})',
        source=f'cell_to_blueprint({cell_key})',
    )


def find_cells_using(
    load_order,
    bases,
    *,
    min_hits: int = 1,
    top_n: int = 20,
) -> list[CellMatch]:
    """Rank cells across `load_order` by placements of target base FormKeys or EditorIDs.

    `bases` may contain `FormKey` instances, EditorID strings (case-insensitive), or a callable
    predicate `fn(base_key, load_order) -> bool`.
    """
    if callable(bases):
        pred = bases
    else:
        target_keys: set[FormKey] = set()
        target_edids: set[str] = set()
        for b in bases:
            if isinstance(b, FormKey):
                target_keys.add(b)
            else:
                target_edids.add(str(b).lower())
        edid_cache: dict[FormKey, str] = {}

        def pred(key: FormKey, lo) -> bool:
            if key in target_keys:
                return True
            if not target_edids:
                return False
            if key not in edid_cache:
                v = lo.resolve(key)
                edid_cache[key] = (v.editor_id or '').lower() if v is not None else ''
            return edid_cache[key] in target_edids

    matches: list[CellMatch] = []
    for cell_view in load_order.records('CELL'):
        hits: dict[FormKey, int] = {}
        for ref in cell_references(load_order, cell_view.form_key):
            base = ref.base
            if isinstance(base, FormKey) and pred(base, load_order):
                hits[base] = hits.get(base, 0) + 1
        total = sum(hits.values())
        if total >= min_hits:
            matches.append(CellMatch(
                cell=cell_view.form_key,
                editor_id=cell_view.editor_id or '',
                total_hits=total,
                matched_bases=hits,
            ))
    matches.sort(key=lambda m: (-m.total_hits, -len(m.matched_bases), m.editor_id, str(m.cell)))
    return matches[:top_n]
