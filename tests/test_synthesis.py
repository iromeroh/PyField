"""Tests for Priority 4 copy / build / synthesize modules:
- games/starfield/packin.py (PKIN expansion, cycle & baked XPCS protection, cell_to_blueprint,
  find_cells_using, classify_asset)
- scene/recipes.py (detect_companions with 2pi wraparound, extract_recipe with carried items &
  max_base_z, stamp_recipe with rigid carried jitter & mirror_x, JSON round-trip)
- scene/furnish.py (3D headroom & atrium voids, access vs shareable service zones,
  against_walls_recipes variant alternation, Placer.to_scene() -> compile_scene, CirculationGraph,
  lighting_gaps & suggest_ceiling_lights, plugin_fingerprint)
"""
from __future__ import annotations

import math
import random
import struct

import pytest

from pyfield import FormKey, LoadOrder, Plugin
from pyfield.core.subrecords import Subrecord
from pyfield.games.starfield.packin import (
    cell_to_blueprint, classify_asset, expand_cell, expand_packin, find_cells_using,
)
from pyfield.scene import (
    Box, CirculationGraph, Item, NewInteriorCell, Placer, Recipe, Room, Scene, SceneLock,
    SceneNode, Transform, compile_scene, detect_companions, extract_recipe, plugin_fingerprint,
    rooms_from_tiles, stamp_recipe, suggest_ceiling_lights,
)

M = 'SynthMaster.esm'


def _obnd(mn, mx) -> bytes:
    return struct.pack('<6f', *mn, *mx)


def _pos_rot(x, y, z, rx=0.0, ry=0.0, rz=0.0) -> bytes:
    return struct.pack('<6f', x, y, z, rx, ry, rz)


@pytest.fixture
def synth_master(tmp_path):
    """Master plugin with furniture, markers, nested/cyclic PKINs, baked XPCS children, and cells."""
    p = Plugin.create(M, 'starfield', flags=0x1)
    with p.transaction() as tx:
        # Real geometry STAT + FURN
        bed = tx.new_record('STAT', 'SurgicalBed01', local_id=0x801, model=r'Meshes\Med\SurgicalBed01.nif')
        bed.node.set_field('OBND', _obnd((-0.6, -1.2, 0.0), (0.6, 1.2, 0.9)))

        tray = tx.new_record('STAT', 'MedTray01', local_id=0x802, model=r'Meshes\Med\MedTray01.nif')
        tray.node.set_field('OBND', _obnd((-0.2, -0.2, 0.0), (0.2, 0.2, 0.1)))

        cart = tx.new_record('STAT', 'MedCart01', local_id=0x803, model=r'Meshes\Med\MedCart01.nif')
        cart.node.set_field('OBND', _obnd((-0.3, -0.3, 0.0), (0.3, 0.3, 0.85)))

        # Invisible marker furniture pointing into Markers/FurnitureMarkers (ordinary EDID!)
        marker_furn = tx.new_record('FURN', 'ToiletSit01', local_id=0x804)
        marker_furn.node.set_field('MODL', b'Meshes\\Markers\\FurnitureMarkers\\ToiletSit.nif\x00')
        marker_furn.node.set_field('OBND', _obnd((-0.3, -0.3, 0.0), (0.3, 0.3, 1.0)))

        # Visible furniture with _NoMarkers suffix (must NOT be classified as a helper!)
        no_marker_bench = tx.new_record('FURN', 'CrowdFurn_Bench_NoMarkers', local_id=0x805)
        no_marker_bench.node.set_field('MODL', b'Meshes\\Furniture\\Bench01.nif\x00')
        no_marker_bench.node.set_field('OBND', _obnd((-0.8, -0.3, 0.0), (0.8, 0.3, 0.5)))

        # Zero-OBND patient animation marker (no model)
        zero_marker = tx.new_record('FURN', 'SurgicalBed01_Patient', local_id=0x806)
        zero_marker.node.set_field('OBND', _obnd((0, 0, 0), (0, 0, 0)))

        # Inner PKIN cell + PKIN (contains bed + tray resting on bed)
        inner_cell = tx.new_record('CELL', 'PKIN_InnerCell', local_id=0x810, cell_flags=1)
        r_bed = tx.new_child_record(inner_cell, 'REFR', 'Inner_Bed', kind=6, subkind=9, local_id=0x811)
        r_bed.base = bed.form_key
        r_bed.node.set_field('DATA', _pos_rot(0.0, 0.0, 0.0))
        r_tray = tx.new_child_record(inner_cell, 'REFR', 'Inner_Tray', kind=6, subkind=9, local_id=0x812)
        r_tray.base = tray.form_key
        r_tray.node.set_field('DATA', _pos_rot(0.1, 0.0, 0.9))

        pkin_inner = tx.new_record('PKIN', 'PKIN_MedBed', local_id=0x813)
        pkin_inner.node.set_field('CNAM', struct.pack('<I', p.codec.encode(inner_cell.form_key)))

        # Outer PKIN cell containing pkin_inner + a cart (nested PKIN)
        outer_cell = tx.new_record('CELL', 'PKIN_OuterCell', local_id=0x814, cell_flags=1)
        r_sub = tx.new_child_record(outer_cell, 'REFR', 'Outer_SubPkin', kind=6, subkind=9, local_id=0x815)
        r_sub.base = pkin_inner.form_key
        r_sub.node.set_field('DATA', _pos_rot(1.0, 0.0, 0.0, 0.0, 0.0, math.pi / 2))
        r_cart = tx.new_child_record(outer_cell, 'REFR', 'Outer_Cart', kind=6, subkind=9, local_id=0x816)
        r_cart.base = cart.form_key
        r_cart.node.set_field('DATA', _pos_rot(-1.0, 0.0, 0.0))

        pkin_outer = tx.new_record('PKIN', 'PKIN_MedBay', local_id=0x817)
        pkin_outer.node.set_field('CNAM', struct.pack('<I', p.codec.encode(outer_cell.form_key)))

        # Self-cyclic PKIN (cycle protection test)
        cyc_cell = tx.new_record('CELL', 'PKIN_CyclicCell', local_id=0x818, cell_flags=1)
        pkin_cyc = tx.new_record('PKIN', 'PKIN_Cyclic', local_id=0x819)
        pkin_cyc.node.set_field('CNAM', struct.pack('<I', p.codec.encode(cyc_cell.form_key)))
        r_self = tx.new_child_record(cyc_cell, 'REFR', 'Self_Ref', kind=6, subkind=9, local_id=0x81A)
        r_self.base = pkin_cyc.form_key
        r_self.node.set_field('DATA', _pos_rot(0.0, 0.0, 0.0))
        r_cyc_bed = tx.new_child_record(cyc_cell, 'REFR', 'Cyc_Bed', kind=6, subkind=9, local_id=0x81B)
        r_cyc_bed.base = bed.form_key
        r_cyc_bed.node.set_field('DATA', _pos_rot(2.0, 0.0, 0.0))

        # Authored hospital cell with:
        #  - unbaked pkin_outer at (10, 0, 0)
        #  - baked pkin_inner at (20, 0, 0) PLUS an already-baked child referencing XPCS=pkin_inner
        #  - a marker_furn (should be skipped when include_helpers=False)
        #  - a no_marker_bench (should be kept!)
        ward = tx.new_record('CELL', 'TestHospitalWard', local_id=0x820, cell_flags=1)
        r_p_out = tx.new_child_record(ward, 'REFR', 'Ward_BayPkin', kind=6, subkind=9, local_id=0x821)
        r_p_out.base = pkin_outer.form_key
        r_p_out.node.set_field('DATA', _pos_rot(10.0, 0.0, 0.0))

        r_p_baked = tx.new_child_record(ward, 'REFR', 'Ward_BakedPkin', kind=6, subkind=9, local_id=0x822)
        r_p_baked.base = pkin_inner.form_key
        r_p_baked.node.set_field('DATA', _pos_rot(20.0, 0.0, 0.0))
        r_baked_child = tx.new_child_record(ward, 'REFR', 'Ward_BakedBed', kind=6, subkind=9, local_id=0x823)
        r_baked_child.base = bed.form_key
        r_baked_child.node.set_field('DATA', _pos_rot(20.0, 0.0, 0.0))
        r_baked_child.node.set_field('XPCS', struct.pack('<I', p.codec.encode(pkin_inner.form_key)))

        r_mark = tx.new_child_record(ward, 'REFR', 'Ward_ToiletMarker', kind=6, subkind=9, local_id=0x824)
        r_mark.base = marker_furn.form_key
        r_mark.node.set_field('DATA', _pos_rot(0.0, 5.0, 0.0))

        r_bench = tx.new_child_record(ward, 'REFR', 'Ward_Bench', kind=6, subkind=9, local_id=0x825)
        r_bench.base = no_marker_bench.form_key
        r_bench.node.set_field('DATA', _pos_rot(0.0, 3.0, 0.0))

        report = tx.commit(tmp_path / M)
    assert report.ok, report.summary()
    return tmp_path


def test_packin_expansion_classifier_and_cell_export(synth_master):
    with LoadOrder.open(synth_master, [M], 'starfield') as lo:
        # 1. Asset classification distinguishes marker paths vs _NoMarkers visible furniture
        info_marker = classify_asset(lo.resolve(FormKey(M, 0x804)))
        assert info_marker.is_marker and info_marker.is_helper and not info_marker.has_geometry
        assert 'marker_model_path' in info_marker.notes

        info_bench = classify_asset(lo.resolve(FormKey(M, 0x805)))
        assert not info_bench.is_marker and not info_bench.is_helper and info_bench.has_geometry and info_bench.is_interactive
        assert 'no_markers_geometry' in info_bench.notes

        info_zero = classify_asset(lo.resolve(FormKey(M, 0x806)))
        assert info_zero.is_marker and not info_zero.has_geometry

        # 2. Nested PKIN expansion composes transforms and tracks provenance
        expanded = expand_packin(lo, FormKey(M, 0x817), transform=Transform.at(10.0, 0.0, 0.0))
        assert len(expanded) == 3  # bed + tray (from inner PKIN) + cart (from outer PKIN)
        by_base = {e.base: e for e in expanded}
        # Cart was at local (-1, 0, 0) in outer PKIN at (10, 0, 0) -> (9, 0, 0)
        assert by_base[FormKey(M, 0x803)].transform.position == pytest.approx((9.0, 0.0, 0.0))
        assert by_base[FormKey(M, 0x803)].packin_chain == (FormKey(M, 0x817),)
        # Inner bed at (10 + 1, 0, 0) = (11, 0, 0) with 2-level provenance chain
        assert by_base[FormKey(M, 0x801)].transform.position == pytest.approx((11.0, 0.0, 0.0))
        assert by_base[FormKey(M, 0x801)].packin_chain == (FormKey(M, 0x817), FormKey(M, 0x813))

        # 3. Cycle protection stops cleanly without infinite recursion
        cyc = expand_packin(lo, FormKey(M, 0x819))
        assert len(cyc) == 1 and cyc[0].base == FormKey(M, 0x801)

        # 4. expand_cell skips baked PKIN (XPCS) so bed isn't duplicated, while expanding unbaked PKIN
        ward_refs = expand_cell(lo, FormKey(M, 0x820), expand_packins=True, skip_baked=True)
        # Expect: 3 from unbaked pkin_outer + 1 baked bed + 1 marker + 1 bench = 6
        assert len(ward_refs) == 6
        # Verify nested pkin_inner inside unbaked pkin_outer was NOT skipped even though pkin_inner is baked at top level?
        # Wait: baked_packins applies to top-level only (recursive calls pass baked_packins=set()), so inner expands!
        beds = [r for r in ward_refs if r.base == FormKey(M, 0x801)]
        assert len(beds) == 2  # one from unbaked pkin_outer, one baked child (NOT 3!)

        # 5. cell_to_blueprint drops invisible helpers by default while keeping _NoMarkers geometry
        bp = cell_to_blueprint(lo, FormKey(M, 0x820), include_helpers=False)
        bp_bases = {n.base for n in bp.nodes}
        assert FormKey(M, 0x804) not in bp_bases   # ToiletSit01 marker excluded
        assert FormKey(M, 0x805) in bp_bases       # CrowdFurn_Bench_NoMarkers kept!
        assert len(bp.nodes) == 5

        # 6. find_cells_using ranks cells containing target bases
        matches = find_cells_using(lo, ['SurgicalBed01'])
        assert matches and matches[0].total_hits >= 1
        assert FormKey(M, 0x820) in {m.cell for m in matches}


def test_companions_recipe_extraction_and_stamping(tmp_path):
    locker_body = FormKey(M, 0x901)
    locker_left = FormKey(M, 0x902)
    locker_right = FormKey(M, 0x903)
    bed_k = FormKey(M, 0x910)
    cart_k = FormKey(M, 0x911)
    tray_k = FormKey(M, 0x912)
    floater_k = FormKey(M, 0x913)

    # 1. detect_companions matches 0 vs 2*pi rotation wraparound
    refs_locker = [
        SceneNode('body', locker_body, Transform((1.0, 2.0, 0.0), (0.0, 0.0, 0.0))),
        SceneNode('door_l', locker_left, Transform((1.0, 2.0, 0.0), (0.0, 0.0, 2 * math.pi - 1e-5))),
        SceneNode('door_r', locker_right, Transform((1.005, 1.995, 0.0), (0.0, 0.0, 0.0))),
        SceneNode('other', bed_k, Transform((5.0, 5.0, 0.0), (0.0, 0.0, 0.0))),
    ]
    groups = detect_companions(refs_locker)
    assert len(groups) == 1 and len(groups[0]) == 3

    # 2. extract_recipe captures anchor + companion cart + carried tray on cart, drops floating piece
    bounds_map = {
        bed_k: Box((-0.6, -1.0, 0.0), (0.6, 1.0, 0.9)),
        cart_k: Box((-0.3, -0.3, 0.0), (0.3, 0.3, 0.8)),
        tray_k: Box((-0.15, -0.15, 0.0), (0.15, 0.15, 0.1)),
        floater_k: Box((-0.2, -0.2, 0.0), (0.2, 0.2, 0.3)),
    }
    role_map = {bed_k: 'anchor', cart_k: 'cart', tray_k: 'clutter', floater_k: 'monitor'}

    anchor = SceneNode('bed', bed_k, Transform.at(10.0, 5.0, 0.0, yaw_deg=90.0))
    cart = SceneNode('cart', cart_k, Transform.at(10.0, 6.2, 0.0, yaw_deg=90.0))
    tray = SceneNode('tray', tray_k, Transform.at(10.05, 6.2, 0.8, yaw_deg=110.0, scale=0.85))
    floater = SceneNode('column_mon', floater_k, Transform.at(10.0, 5.5, 1.9, yaw_deg=90.0))

    rec = extract_recipe(
        [anchor, cart, tray, floater], anchor,
        name='treatment_bay', variant='v1', radius=1.5, max_base_z=1.5,
        bounds_fn=lambda n: bounds_map[n.base],
        role_fn=lambda n: role_map[n.base],
        movable_roles=('cart',),
    )
    ids = {p.id: p for p in rec.pieces}
    assert set(ids) == {'anchor', 'cart', 'tray'}  # floater at z=1.9 dropped!
    assert ids['tray'].carried_by == 'cart'
    assert ids['tray'].transform.scale == pytest.approx(0.85)

    # JSON round-trip
    saved = rec.save(tmp_path / 'bay.recipe.json')
    reloaded = Recipe.load(saved)
    assert len(reloaded.pieces) == 3 and reloaded.pieces[2].carried_by == 'cart'

    # 3. stamp_recipe with jitter moves cart AND carries tray rigidly along with it!
    at = Transform.at(0.0, 0.0, 0.0)
    base_grp = stamp_recipe(reloaded, at, prefix='bay0')
    jit_grp = stamp_recipe(reloaded, at, prefix='bay1', jitter={'cart': (0.3, 0.3, 15.0)}, rng=random.Random(42))

    b_nodes = {n.id.split('/')[-1]: w for n, w in base_grp.walk() if n.base}
    j_nodes = {n.id.split('/')[-1]: w for n, w in jit_grp.walk() if n.base}
    assert not b_nodes['cart'].close_to(j_nodes['cart'])  # cart actually jittered
    # Relative transform of tray in cart's frame is preserved identically!
    rel_before = b_nodes['tray'].relative_to(b_nodes['cart'])
    rel_after = j_nodes['tray'].relative_to(j_nodes['cart'])
    assert rel_before.close_to(rel_after, pos_tol=1e-5, rot_tol=1e-5)

    # 4. mirror_x flips companion across local X
    mir_grp = stamp_recipe(reloaded, at, prefix='bay_mir', mirror_x=True)
    m_nodes = {n.id.split('/')[-1]: w for n, w in mir_grp.walk() if n.base}
    assert m_nodes['cart'].position[0] == pytest.approx(-b_nodes['cart'].position[0], abs=1e-5)


def test_furnish_3d_envelopes_recipes_circulation_and_compile(synth_master, tmp_path):
    # Build two 3x3 rooms on deck L0 (z=0) and one room on deck L1 (z=4)
    tiles_a = [(x * 4.0, y * 4.0, 0.0) for x in range(3) for y in range(3)]
    tiles_b = [(x * 4.0, y * 4.0, 0.0) for x in range(4, 7) for y in range(3)]
    tiles_up = [(x * 4.0, y * 4.0, 4.0) for x in range(3) for y in range(3)]
    rooms = rooms_from_tiles(tiles_a + tiles_b + tiles_up, step=4.0)
    assert len(rooms) == 3
    r_a, r_b, r_up = rooms[0], rooms[1], rooms[2]

    # 1. Headroom & atrium void (H02): 2.8m ceiling over room A, open atrium void in center
    r_a.ceiling = 2.8
    r_a.set_ceiling_box((2.0, 2.0, 6.0, 6.0), None)
    assert r_a.headroom_at(0.0, 0.0) == 2.8
    assert r_a.headroom_at(4.0, 4.0) is None

    shower = Item(FormKey(M, 0x801), 'TallShower', (-0.5, -0.5, 0.0), (0.5, 0.5, 4.1))
    placer = Placer(r_a, seed=1)
    assert placer.try_place(shower, 0.0, 0.0, 0, 1) is None        # rejected under 2.8m ceiling!
    assert placer.try_place(shower, 4.0, 4.0, 0, 1) is not None    # accepted in open atrium void!

    # 2. Access clearance vs shareable service zone (H01)
    bed = Item(FormKey(M, 0x801), 'WardBed', (-0.6, -1.0, 0.0), (0.6, 1.0, 0.9),
               access=(1.0, 0.0, 0.0, 0.0), service=(0.0, 0.0, 1.0, 1.0))
    monitor = Item(FormKey(M, 0x803), 'BedsideMonitor', (-0.2, -0.2, 0.0), (0.2, 0.2, 1.2))
    r_b.ceiling = 3.0
    pb = Placer(r_b, seed=2)
    p_bed = pb.try_place(bed, 20.0, 4.0, 0, 1)
    assert p_bed is not None
    # Monitor cannot sit in the bed's front access apron; inside the bedside service zone it
    # requires allow_service=True (ordinary items stay out, bedside equipment can share it)
    assert pb.try_place(monitor, 20.0, 5.5, 0, 1, allow_service=True) is None
    assert pb.try_place(monitor, 21.3, 4.0, 0, 1, allow_service=False) is None
    assert pb.try_place(monitor, 21.3, 4.0, 0, 1, allow_service=True) is not None

    # 3. Variant-alternating wall recipe stamping & to_scene() -> compile_scene()
    r_up.ceiling = 3.0
    r_up.reserve_zone((-2.0, -2.0, 2.0, 2.0), reason='existing')
    a1 = SceneNode('a', FormKey(M, 0x801), Transform.at(0, 0, 0))
    rec_a = extract_recipe(
        [a1, SceneNode('c', FormKey(M, 0x803), Transform.at(0.9, 0, 0))],
        a1,
        name='bay_v1', variant='v1',
        bounds_fn=lambda n: Box((-0.5, -0.8, 0), (0.5, 0.8, 0.9)) if n.base == FormKey(M, 0x801) else Box((-0.25, -0.25, 0), (0.25, 0.25, 0.85)),
    )
    a2 = SceneNode('a', FormKey(M, 0x801), Transform.at(0, 0, 0))
    rec_b = extract_recipe(
        [a2, SceneNode('c', FormKey(M, 0x802), Transform.at(-0.9, 0, 0))],
        a2,
        name='bay_v2', variant='v2',
        bounds_fn=lambda n: Box((-0.5, -0.8, 0), (0.5, 0.8, 0.9)) if n.base == FormKey(M, 0x801) else Box((-0.2, -0.2, 0), (0.2, 0.2, 0.1)),
    )
    pu = Placer(r_up, seed=7)
    n_stamped = pu.against_walls_recipes([rec_a, rec_b], count=3, gap=0.4)
    assert n_stamped == 3
    # Adjacent bays alternated variants
    names = [g.id.split('/')[-1].rsplit('_', 1)[0] for g in pu.stamped_groups]
    assert names[0] != names[1]

    # Compile synthesized scene into a real Starfield ESM and validate!
    scene = pu.to_scene('SynthesizedDeck')
    assert not scene.check()
    with LoadOrder.open(synth_master, [M], 'starfield') as lo:
        mod = Plugin.create('SynthOut.esm', 'starfield', [M], flags=0x1)
        mod.set_master_kinds({M: 'full'})
        with mod.transaction() as tx:
            res = compile_scene(
                scene, tx, lo,
                NewInteriorCell('Synth_WardCell', FormKey(M, 0x820), name='Synthesized Ward'),
                SceneLock(tmp_path / 'synth.lock.json', scene.name),
            )
            report = tx.commit(tmp_path / 'SynthOut.esm', load_order=LoadOrder(lo.plugins + [mod]))
        assert report.ok, report.summary()
        assert len(res.created) == 6  # 3 bays * 2 pieces each

    # 4. Multi-deck circulation graph (H03)
    cg = CirculationGraph([r_a, r_b, r_up])
    cg.connect(r_a.name, r_b.name, 'door')
    assert cg.unreachable_from(r_a.name) == {r_up.name}
    cg.add_teleport_links([((0.0, 0.0, 0.0), (0.0, 0.0, 4.0))])
    assert cg.unreachable_from(r_a.name) == set()
    assert cg.shortest_path(r_b.name, r_up.name) == [r_b.name, r_a.name, r_up.name]

    # 5. Lighting gaps & void-aware ceiling light synthesis (H10, H24)
    suggested = suggest_ceiling_lights(r_a, spacing=4.0, fixture_drop=0.15, avoid_voids=True)
    assert suggested
    # Every suggested light avoids the (2..6, 2..6) atrium void and sits at z = 2.8 - 0.15 = 2.65
    for lx, ly, lz in suggested:
        assert not (2.0 <= lx <= 6.0 and 2.0 <= ly <= 6.0)
        assert lz == pytest.approx(2.65)
    gaps_empty = r_a.lighting_gaps([])
    gaps_lit = r_a.lighting_gaps([(x, y, z, 5.0) for x, y, z in suggested])
    assert len(gaps_lit) < len(gaps_empty)

    # 6. Baseline plugin fingerprint (H11)
    fp = plugin_fingerprint(synth_master / M)
    assert len(fp) == 64 and fp == plugin_fingerprint(synth_master / M)
