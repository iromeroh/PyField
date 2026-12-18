"""Overlay locations: surface block heights, terrain origin, and a full site built against Starfield.esm."""
import math
import os
import struct
from pathlib import Path

import pytest

from pyfield import Plugin
from pyfield.games.starfield.btd import CHUNK, BtdFile
from pyfield.games.starfield.overlay import (APOLLO_TERRAIN, EOVR_ENTRY, OverlaySite, blank_terrain,
                                             block_heights_fnam, build_overlay, fnam_border_matches, origin_cell,
                                             place_map_marker)
from test_landscape import make_btd

SF = Path(os.environ.get('PYFIELD_STARFIELD_DATA',
                         r'C:\Program Files (x86)\Steam\steamapps\common\Starfield\Data'))


def test_origin_cell_matches_vanilla_blocks():
    assert origin_cell(3) == (-1, -1)          # Apollo
    assert origin_cell(10) == (-5, -5)         # Cydonia (calibrated with 3,456 ground objects)
    assert origin_cell(14) == (-7, -7)         # New Atlantis


def test_add_location_special_ref_layout_and_dedup():
    from pyfield import FormKey
    from pyfield.games.starfield.overlay import MAP_MARKER_REF_TYPE, add_location_special_ref
    p = Plugin.create('Test.esm', 'starfield', ['Starfield.esm'], flags=0x1)
    p.set_master_kinds({'Starfield.esm': 'full'})
    with p.transaction() as tx:
        loc = tx.new_record('LCTN', 'Test_Loc')
        add_location_special_ref(p, loc.node, MAP_MARKER_REF_TYPE, FormKey('Test.esm', 0x900),
                                 FormKey('Test.esm', 0x801), grid=(-3, -1))
        add_location_special_ref(p, loc.node, MAP_MARKER_REF_TYPE, FormKey('Test.esm', 0x900),
                                 FormKey('Test.esm', 0x801), grid=(-3, -1))
    lcsr = bytes(loc.node.get('LCSR').data)
    assert len(lcsr) == 20
    assert struct.unpack('<IIIhhI', lcsr) == (0x2271F, 0x01000900, 0x01000801, -1, -3, 0xFFFFFFFF)


def test_fnam_is_each_cells_corner_height():
    t = BtdFile.parse(make_btd(3, -500.0, 1000.0, lambda x, y: x * 0.1 + y * 0.05))
    fnam = block_heights_fnam(t, -500.0, 1000.0)
    assert len(fnam) == 2 * 9
    for i, (u,) in enumerate(struct.iter_unpack('<H', fnam)):
        x, y = i % 3, i // 3
        corner = x * CHUNK * 0.1 + y * CHUNK * 0.05
        assert abs(-500 + u / 65535 * 1500 - corner) < 0.05
    assert fnam_border_matches(t, fnam, -500.0, 1000.0)
    other = bytearray(fnam)
    other[0:2] = b'\0\0'
    assert not fnam_border_matches(t, bytes(other), -500.0, 1000.0)


def test_blank_terrain_keeps_size_and_aux():
    src = BtdFile.parse(make_btd(3, -500.0, 1000.0))
    t = blank_terrain(src, 2.5)
    hf = t.heightfield((0, 0))
    assert t.cells == src.cells and max(abs(v - 2.5) for v in hf.values) < 0.03
    assert bytes(t.chunk(0)[CHUNK * CHUNK * 2:]) == bytes(src.chunk(0)[CHUNK * CHUNK * 2:])


@pytest.mark.corpus
def test_build_site_on_luna(tmp_path):
    if not (SF / 'Starfield.esm').exists():
        pytest.skip('Starfield not installed')
    from pyfield.assets.index import AssetIndex
    from pyfield.core.loadorder import LoadOrder
    from pyfield.games.starfield.assets import RULES
    from pyfield.games.tes4family import StringTables
    assets = AssetIndex(SF, RULES, [], include_loose=False)
    terrain = blank_terrain(BtdFile.parse(assets.read(APOLLO_TERRAIN)))
    with LoadOrder.open(SF, ['Starfield.esm']) as lo:
        luna = lo.find_editor_id('LunaPlanetData')[0]
        site = OverlaySite('PFTest', 'PF Test', luna.form_key, 0.3, 1.2, cells=3)
        plugin = Plugin.create('PFOverlayUnit.esm', 'starfield', ['Starfield.esm'], flags=0x1)
        plugin.set_master_kinds({'Starfield.esm': 'full'})
        with plugin.transaction() as tx:
            tx.strings = StringTables(AssetIndex(SF, RULES, ['Starfield.esm'], include_loose=False))
            built = build_overlay(tx, lo, site, terrain)
            place_map_marker(tx, lo, built, site.name, (0.0, 0.0, 0.0), (20.0, 20.0, 0.0))
            report = tx.commit(tmp_path / 'PFOverlayUnit.esm', load_order=LoadOrder(lo.plugins + [plugin]))
        assert not report.errors
        written = Plugin.open(tmp_path / 'PFOverlayUnit.esm')
        counts = written.index.signature_counts()
        assert (counts['WRLD'], counts['LCTN'], counts['SFBK'], counts['PNDT'], counts['CELL']) == (1, 1, 1, 1, 10)
        planet = next(written.records('PNDT'))
        lat, lon, world, flag = EOVR_ENTRY.unpack(bytes(planet.get('EOVR').data))
        assert (lat, lon, flag) == (0.3, 1.2, 1) and world == next(written.records('WRLD')).form_id
        assert not any(f.signature == 'CNAM' and len(f.data) % 20 == 0 and f.data for f in planet.fields)
        vanilla = lo.plugin('Starfield.esm').find(planet.form_id)
        assert [f.signature for f in planet.fields] == \
            ['EOVR' if f.signature == 'CNAM' and len(f.data) == 40 else f.signature for f in vanilla.fields]
        block = next(written.records('SFBK'))
        assert bytes(block.get('ANAM').data) == b'Data\\Terrain\\PFTestWorld.btd\0'
        loc = next(written.records('LCTN'))
        lcsr = bytes(loc.get('LCSR').data)
        assert len(lcsr) == 20
        rt, ref, cont, gy, gx, unk = struct.unpack('<IIIhhI', lcsr)
        assert (rt, cont, gy, gx, unk) == (0x2271F, world, 0, 0, 0xFFFFFFFF)
        written.close()


def test_landing_spot_is_closest_clear_point():
    from types import SimpleNamespace
    from pyfield.games.starfield.outpost import OutpostPlan, landing_spot
    from pyfield.scene.transform import Transform
    refs = [SimpleNamespace(placed=Transform.at(x, y, 0)) for x in range(-30, 31, 5) for y in range(-30, 31, 5)]
    plan = OutpostPlan('t', refs=refs, cells=4)
    (x, y), d = landing_spot(plan, clearance=40.0)
    assert d >= 40.0 and math.hypot(x, y) < 80.0


def test_biome_map_projection_round_trip_and_parse():
    from pyfield.games.starfield.biomes import BiomeMap, angular_distance
    for lat, lon in ((0.3, 1.0), (-0.6, -2.0), (0.05, 3.0), (-1.0, 0.4)):
        g, x, y = BiomeMap.to_cell(lat, lon)
        assert g == (0 if lat >= 0 else 1)
        back = BiomeMap.to_latlon(g, x, y)
        assert angular_distance((lat, lon), back) < 0.02
    # a two-biome synthetic map: north grid all biome 7, south all biome 9
    import struct as st
    cells = 4 * 4
    data = st.pack('<HI2I', 0x105, 2, 7, 9) + st.pack('<I', 2)
    for fid in (7, 9):
        data += st.pack('<3I', 4, 4, cells) + st.pack(f'<{cells}I', *([fid] * cells)) + st.pack('<I', cells) + bytes(cells)
    bm = BiomeMap.parse('Test', data, {7: 'SavannaLife01', 9: 'OceanLife02'})
    assert bm.biome_at(0.4, 1.0) == 'SavannaLife01' and bm.biome_at(-0.4, 1.0) == 'OceanLife02'
    assert bm.is_water(9) and not bm.is_water(7)


def test_biome_junctions_find_shared_corners():
    import struct as st
    from pyfield.games.starfield.biomes import BiomeMap, find_junctions
    w = h = 8
    north = [1 if x < 4 else (2 if y < 4 else 3) for y in range(h) for x in range(w)]   # 3 biomes meet at (4, 4)
    south = [3] * (w * h)
    data = st.pack('<HI3I', 0x105, 3, 1, 2, 3) + st.pack('<I', 2)
    for grid in (north, south):
        data += st.pack('<3I', w, h, len(grid)) + st.pack(f'<{len(grid)}I', *grid) + st.pack('<I', len(grid)) + bytes(len(grid))
    bm = BiomeMap.parse('T', data, {1: 'SavannaLife01', 2: 'MountainsLife02', 3: 'OceanLife03'})
    mixed = find_junctions(bm, min_land_biomes=2, max_lat_deg=90)
    assert mixed and set(mixed[0].biomes) >= {'SavannaLife01', 'MountainsLife02'}
    coast = find_junctions(bm, min_land_biomes=1, coast=True, need=['Savanna'], max_lat_deg=90)
    assert coast and all(j.water and 'SavannaLife01' in j.biomes for j in coast)


def test_standalone_outpost_bundling_and_packin_expansion(tmp_path):
    from types import SimpleNamespace
    from pyfield import FormKey
    from pyfield.assets.index import AssetIndex
    from pyfield.core.loadorder import LoadOrder
    from pyfield.errors import UnsupportedOperation
    from pyfield.games.starfield.assets import RULES
    from pyfield.games.starfield.outpost import (
        BundleResult, OutpostBuild, PlannedRef, _prepare_bundled_refs, _resolve_bundle_plugins,
    )
    from pyfield.scene.transform import Transform
    from pyfield.transplant import apply_transplant

    # 1. Synthetic Starfield.esm + CustomProps.esm with custom STAT, nested PKIN, and rebuild-only TERM
    sf_p = Plugin.create('Starfield.esm', 'starfield', flags=0x1)
    with sf_p.transaction() as tx:
        tx.new_record('STAT', 'Vanilla_Rock', local_id=0x800, model=r'Meshes\Vanilla\Rock.nif')
        tx.commit(tmp_path / 'Starfield.esm')

    # Write a fake custom NIF loose file owned by CustomProps
    nif_path = tmp_path / 'meshes' / 'customprops' / 'lamp.nif'
    nif_path.parent.mkdir(parents=True, exist_ok=True)
    nif_path.write_bytes(b'Gamebryo File Format, Version 20.2.0.7\n')

    props_p = Plugin.create('CustomProps.esm', 'starfield', ['Starfield.esm'], flags=0x1)
    props_p.set_master_kinds({'Starfield.esm': 'full'})
    with props_p.transaction() as tx:
        lamp = tx.new_record('STAT', 'CP_Lamp', local_id=0x801, model=r'Meshes\CustomProps\Lamp.nif')
        stool = tx.new_record('STAT', 'CP_Stool', local_id=0x802, model=r'Meshes\CustomProps\Lamp.nif')
        # Nested PKIN prefab cell containing stool
        pcell = tx.new_record('CELL', 'CP_PkinCell', local_id=0x803, cell_flags=1)
        pref = tx.new_child_record(pcell, 'REFR', 'CP_PkinStool', kind=6, subkind=9, local_id=0x804)
        pref.base = stool.form_key
        pref.node.set_field('DATA', struct.pack('<6f', 1.5, 0.0, 0.0, 0.0, 0.0, 0.0))
        pkin = tx.new_record('PKIN', 'CP_Set', local_id=0x805)
        pkin.node.set_field('CNAM', struct.pack('<I', props_p.codec.encode(pcell.form_key)))
        # Rebuild-only record type (TERM is not in TRANSPLANT_POLICY)
        term = tx.new_record('TERM', 'CP_Term', local_id=0x806)
        term.name = 'Custom Terminal'
        tx.commit(tmp_path / 'CustomProps.esm')

    with LoadOrder.open(tmp_path, ['Starfield.esm', 'CustomProps.esm'], 'starfield') as lo:
        assert _resolve_bundle_plugins(lo, 'non_official') == {'customprops.esm'}
        assets = AssetIndex(tmp_path, RULES, ['CustomProps.esm'], include_loose=True)

        lamp_v = lo.resolve(FormKey('CustomProps.esm', 0x801))
        pkin_v = lo.resolve(FormKey('CustomProps.esm', 0x805))
        term_v = lo.resolve(FormKey('CustomProps.esm', 0x806))
        rock_v = lo.resolve(FormKey('Starfield.esm', 0x800))

        def mk_planned(fid, view, x):
            ref = SimpleNamespace(form_id=fid, disabled=False, sections=('workshop_items',), linked_refs=())
            return PlannedRef(ref=ref, base=view.form_key, view=view, world=Transform.at(x, 0, 0),
                              placed=Transform.at(x, 0, 0))

        # Case A: pure copyable STAT + modded PKIN -> 100% standalone (CustomProps.esm NOT a master!)
        refs_clean = [mk_planned(1, lamp_v, 0.0), mk_planned(2, pkin_v, 5.0), mk_planned(3, rock_v, 10.0)]
        eff, plans, bundle = _prepare_bundled_refs(
            lo, refs_clean, {'customprops.esm'}, expand_bundled_packins=True, asset_index=assets,
        )
        assert bundle.expanded_packins == 1
        assert not bundle.kept_as_master
        assert len(plans) == 1
        # PKIN at x=5 with child stool at local +1.5 -> world x=6.5
        stool_ref = next(r for r in eff if r.base == FormKey('CustomProps.esm', 0x802))
        assert stool_ref.placed.position == pytest.approx((6.5, 0.0, 0.0))

        out_p = Plugin.create('StandaloneOutpost.esm', 'starfield', ['Starfield.esm'], flags=0x1)
        out_p.set_master_kinds({'Starfield.esm': 'full'})
        with out_p.transaction() as tx:
            res = apply_transplant(plans[0], tx, editor_id_prefix='SO_', asset_index=assets, include_loose=True)
            bundle.mapping.update(res.mapping)
            bundle.assets.update(res.assets)
            bundle.copied_records += len(res.records)
            report = tx.commit(tmp_path / 'StandaloneOutpost.esm', load_order=LoadOrder(lo.plugins + [out_p]))
        assert report.ok, report.summary()
        assert bundle.copied_records == 2
        assert 'meshes/customprops/lamp.nif' in bundle.assets
        written = Plugin.open(tmp_path / 'StandaloneOutpost.esm')
        assert written.masters == ['Starfield.esm']  # CustomProps.esm completely eliminated!
        written.close()

        # assets_to_pack merges terrain + bundled assets
        dummy_terrain = BtdFile.parse(make_btd(3, -500.0, 1000.0))
        ob = OutpostBuild(SimpleNamespace(terrain_path='terrain/test.btd'), dummy_terrain, bundled=bundle)
        to_pack = ob.assets_to_pack()
        assert 'terrain/test.btd' in to_pack and 'meshes/customprops/lamp.nif' in to_pack

        # Case B: mixed plugin (copyable STAT + rebuild-only TERM) -> non-strict splits cleanly, strict raises
        refs_mixed = [mk_planned(1, lamp_v, 0.0), mk_planned(4, term_v, 2.0)]
        _, plans_m, bundle_m = _prepare_bundled_refs(
            lo, refs_mixed, {'customprops.esm'}, expand_bundled_packins=True,
            strict_bundle=False, asset_index=assets,
        )
        assert len(plans_m) == 1 and plans_m[0].roots == [FormKey('CustomProps.esm', 0x801)]
        assert FormKey('CustomProps.esm', 0x806) in bundle_m.kept_as_master

        with pytest.raises(UnsupportedOperation):
            _prepare_bundled_refs(
                lo, refs_mixed, {'customprops.esm'}, expand_bundled_packins=True,
                strict_bundle=True, asset_index=assets,
            )
