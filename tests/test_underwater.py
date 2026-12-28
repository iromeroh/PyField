"""Unit tests for Starfield underwater lair & ocean island pipeline (`underwater.py`)."""
from __future__ import annotations

import math
import struct

from pyfield import FormKey, Plugin
from pyfield.core.loadorder import LoadOrder
from pyfield.core.nodes import GroupNode, RecordNode
from pyfield.core.subrecords import Subrecord
from pyfield.games.starfield.btd import BtdFile
from pyfield.games.starfield.overlay import OverlayResult, origin_cell
from pyfield.games.starfield.underwater import (
    COLLISION_MARKER_RAW,
    DATA_SLATE_BOOK_DONOR,
    EMPTY_TRIGGER,
    EMPTY_TRIGGER_RAW,
    KIOSK_TERM_DONOR,
    KW_LOC_HOUSE,
    KW_LOC_PLAYER_HOUSE,
    KW_LOC_SETTLEMENT,
    KW_SEALED_ENV_RAW,
    MISSION_BOARD_ACTI_DONOR,
    OCEAN_PLANET_PRESETS,
    SF,
    TOILET_SIT_FURN,
    VANILLA_COFFEE_ALCH,
    VANILLA_CONT_DONOR,
    VANILLA_DISTILLED_WATER_ALCH,
    VANILLA_FRIDGE_STAT,
    VANILLA_SHIPBUILDER,
    VANILLA_STOVE_01,
    VANILLA_WORKBENCH_FOOD,
    WALL_TERM_DONOR,
    HabRoom,
    _add_exterior_home_workshop,
    _add_location_keywords,
    _choose_entrance_wall_mounts,
    _extend_landing_pad_stairs,
    _make_shipbuilder_activator,
    _make_vanilla_fridge_container,
    _make_vanilla_galley_workbench,
    build_classified_home_quest,
    compiled_script_bytes,
    index_sealed_volumes,
    lock_sfbk_fnam_to_zero,
    restore_sealed_hab_volumes,
    sculpt_ocean_terrain,
    wire_coffee_machines,
    wire_interactive_bathrooms,
    wire_room_furnishing_terminal,
)
from pyfield.games.vmad import Vmad
from pyfield.scene.compile import cell_children_group
from pyfield.scene.transform import Transform
from test_landscape import make_btd


def test_compiled_papyrus_scripts_bundled_and_valid():
    names = (
        'PFClassifiedBoard',
        'PFClassifiedBuyFrag',
        'PFClassifiedHomeQuest',
        'PFCoffeeDispenser',
        'PFHomeFurnTerminal',
        'PFShipbuilderActivator',
        'PFWaterFixtureToggle',
    )
    packed = compiled_script_bytes(names)
    assert len(packed) == 7
    for name in names:
        raw = packed[f'scripts/{name}.pex']
        assert len(raw) > 100
        # Starfield PEX files start with 0xFA57C0DE (little-endian: de c0 57 fa)
        assert raw[:4] == b'\xde\xc0\x57\xfa'


def test_sculpt_ocean_terrain_seamount_and_island():
    base = BtdFile.parse(make_btd(4, 0.0, 250.0, lambda x, y: 0.0))

    # Underwater seamount mode
    sea = sculpt_ocean_terrain(base, summit_z=165.0, plateau_r=60.0, island=False)
    hf = sea.heightfield(origin_cell(4))
    assert abs(hf.at(0.0, 0.0) - 165.0) < 1.5
    # Border samples strictly 0.0 m (zero square edges)
    assert hf.at(-198.0, 0.0) == 0.0
    assert hf.at(0.0, 198.0) == 0.0
    assert hf.at(-198.0, -198.0) == 0.0

    # Tropical island mode rises above waterline
    isl = sculpt_ocean_terrain(base, summit_z=165.0, plateau_r=60.0, island=True, waterline_z=181.0)
    ihf = isl.heightfield(origin_cell(4))
    assert ihf.at(0.0, 0.0) >= 184.5
    assert ihf.at(-198.0, 0.0) == 0.0


def test_lock_sfbk_fnam_to_zero():
    p = Plugin.create('Test.esm', 'starfield', [SF], flags=0x1)
    p.set_master_kinds({SF: 'full'})
    with p.transaction() as tx:
        blk = tx.new_record('SFBK', 'TestBlock')
        blk.node.fields = [
            blk.node.fields[0],
            Subrecord('ENAM', struct.pack('<ff', -100.0, 300.0)),
            Subrecord('FNAM', struct.pack('<4H', 50000, 50000, 50000, 50000)),
        ]
        lock_sfbk_fnam_to_zero(blk.node)
    vals = struct.unpack('<4H', blk.node.get('FNAM').data)
    q0 = round((0.0 - (-100.0)) / 400.0 * 65535)
    assert vals == (q0, q0, q0, q0)


def _make_synthetic_master() -> Plugin:
    """Create a tiny synthetic Starfield.esm containing donor records & a sealed PKIN storage cell."""
    sf = Plugin.create(SF, 'starfield', [], flags=0x1)
    tail = sf.adapter.header_tail()
    with sf.transaction() as tx:
        # Structural hab child STAT
        stat = tx.new_record('STAT', 'HabMidPod01', local_id=0x100)
        # Donor records for terminal, book, mission board, trigger, toilet sit marker
        tx.new_record('ACTI', 'EmptyTrigger', local_id=EMPTY_TRIGGER.local_id)
        term = tx.new_record('TERM', 'DefaultBlankKioskTerminal', local_id=KIOSK_TERM_DONOR.local_id)
        term.node.fields = [
            term.node.fields[0],
            Subrecord('DNAM', struct.pack('<I', 0x001AE41C)),
            Subrecord('FULL', b'Terminal\0'),
        ]
        book = tx.new_record('BOOK', 'BE_KT04_DataSlate03b', local_id=DATA_SLATE_BOOK_DONOR.local_id)
        book.node.fields = [
            book.node.fields[0],
            Subrecord('FULL', b'Slate\0'),
            Subrecord('DESC', b'Body\0'),
            Subrecord('DATA', struct.pack('<If', 0, 0.0)),
        ]
        mb = tx.new_record('ACTI', 'MissionBoardConsole', local_id=MISSION_BOARD_ACTI_DONOR.local_id)
        mb.node.fields = [
            mb.node.fields[0],
            Subrecord('FULL', b'Mission Board\0'),
        ]
        tx.new_record('FURN', 'Ship_ToiletSit01_FURN', local_id=TOILET_SIT_FURN.local_id)
        fridge = tx.new_record('STAT', 'Fridge01', local_id=VANILLA_FRIDGE_STAT.local_id)
        fridge.node.fields = [fridge.node.fields[0], Subrecord('MODL', b'SetDressing\\Fridge01.nif\0')]
        locker = tx.new_record('CONT', 'CaptainsLocker01', local_id=VANILLA_CONT_DONOR.local_id)
        locker.node.fields = [locker.node.fields[0], Subrecord('FULL', b'Locker\0'), Subrecord('MODL', b'Locker.nif\0')]
        stove = tx.new_record('STAT', 'KitchenModACounterStove01', local_id=VANILLA_STOVE_01.local_id)
        stove.node.fields = [stove.node.fields[0], Subrecord('MODL', b'SetDressing\\Stove01.nif\0')]
        wbfood = tx.new_record('FURN', 'WorkbenchFood', local_id=VANILLA_WORKBENCH_FOOD.local_id)
        wbfood.node.fields = [wbfood.node.fields[0], Subrecord('FULL', b'Cooking Station\0'), Subrecord('MODL', b'Food.nif\0'), Subrecord('WBDT', b'\x05')]
        sb = tx.new_record('ACTI', 'OutpostShipbuilderActivator', local_id=VANILLA_SHIPBUILDER.local_id)
        sb.node.fields = [sb.node.fields[0], Subrecord('FULL', b'Shipbuilder\0'), Subrecord('MODL', b'SB.nif\0')]

        # Storage cell containing a structural STAT child + a solid 0x00000021 CollisionMarker XPRM volume
        cell = tx.new_record('CELL', 'PackInTestHabStorageCell', local_id=0x200)
        grp = cell_children_group(sf, cell.node, 9)
        # Child STAT ref
        stat_ref = RecordNode.new(
            sf.spec, 'REFR', 0x201,
            [
                Subrecord('NAME', struct.pack('<I', stat.node.form_id)),
                Subrecord('DATA', struct.pack('<6f', 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)),
            ],
            0x0, tail,
        )
        # Solid CollisionMarker sealed volume (0x21 + XCOL + XPRM + BFCB BGSKeywordForm_Component + ENV_SealedEnvironment)
        vol_ref = RecordNode.new(
            sf.spec, 'REFR', 0x202,
            [
                Subrecord('BFCB', b'BGSKeywordForm_Component\0'),
                Subrecord('KSIZ', struct.pack('<I', 1)),
                Subrecord('KWDA', struct.pack('<I', KW_SEALED_ENV_RAW)),
                Subrecord('BFCE', b''),
                Subrecord('NAME', struct.pack('<I', COLLISION_MARKER_RAW)),
                Subrecord('XPRM', struct.pack('<3f3ffI', 4.0, 4.0, 2.5, 0.2, 0.6, 0.8, 0.3, 1)),
                Subrecord('XCOL', b'\x01\x00\x00\x00\x00\x00\x00\x00'),
                Subrecord('DATA', struct.pack('<6f', 0.0, 0.0, 1.5, 0.0, 0.0, 0.0)),
            ],
            0x0, tail,
        )
        grp.append(stat_ref)
        grp.append(vol_ref)

        # PKIN pointing via CNAM to the storage cell
        pkin = tx.new_record('PKIN', 'OutpostPI_TestRoundHab01', local_id=0x300)
        pkin.node.fields = [
            pkin.node.fields[0],
            Subrecord('CNAM', struct.pack('<I', cell.node.form_id)),
        ]
    return sf


def _make_dummy_overlay(tx, plugin: Plugin) -> OverlayResult:
    pcell = tx.new_record('CELL', 'TestWorldPersistent', local_id=0x801)
    ecell = tx.new_record('CELL', 'TestWorldExt00', local_id=0x802)
    loc = tx.new_record('LCTN', 'TestLocation', local_id=0x803)
    res = OverlayResult()
    res.persistent_cell = pcell.form_key
    res.cells = {(0, 0): ecell.form_key}
    res.location = loc
    return res


def test_sealed_volume_auto_index_sanitizes_collision_markers_and_deduplicates():
    sf = _make_synthetic_master()
    lo = LoadOrder([sf])

    vidx = index_sealed_volumes(lo)
    pkin_key = FormKey(SF, 0x300)
    stat_key = FormKey(SF, 0x100)
    assert pkin_key in vidx.by_pkin
    assert stat_key in vidx.by_child_stat
    assert pkin_key in vidx.pkin_has_solid_col

    mod = Plugin.create('Mod.esm', 'starfield', [SF], flags=0x1)
    mod.set_master_kinds({SF: 'full'})
    with mod.transaction() as tx:
        ov = _make_dummy_overlay(tx, mod)
        # Pass BOTH the PKIN and its spawned child STAT at the exact same spot: must deduplicate!
        rooms, stats = restore_sealed_hab_volumes(
            tx, ov,
            [
                (pkin_key, 'OutpostPI_TestRoundHab01', Transform.at(10.0, 20.0, 169.0)),
                (stat_key, 'HabMidPod01', Transform.at(10.0, 20.0, 169.0)),
            ],
            vidx,
        )
    assert stats['sealed_env_xprm_volumes'] == 1
    assert len(rooms) == 1
    assert rooms[0].name == 'Round Hab 1'
    assert rooms[0].contains((11.0, 21.0, 170.0))
    assert not rooms[0].contains((50.0, 50.0, 170.0))

    # Verify emitted REFR is non-solid EmptyTrigger (0x573F), zero XCOL, keeps BGSKeywordForm_Component
    ecell = mod.get(ov.cells[(0, 0)])
    tgrp = cell_children_group(mod, ecell, 9)
    refrs = [r for r in tgrp.children if getattr(r, 'signature', None) == 'REFR']
    assert len(refrs) == 1
    r0 = refrs[0]
    assert int.from_bytes(r0.get('NAME').data[:4], 'little') == EMPTY_TRIGGER_RAW
    assert r0.get('XCOL') is None
    assert r0.get('XPRM') is not None
    assert r0.get('BFCB') is not None and r0.get('KWDA') is not None


def test_rooms_terminal_bathrooms_and_classified_ads_quest():
    sf = _make_synthetic_master()
    lo = LoadOrder([sf])
    mod = Plugin.create('ShowcaseHome.esm', 'starfield', [SF], flags=0x1)
    mod.set_master_kinds({SF: 'full'})

    with mod.transaction() as tx:
        ov = _make_dummy_overlay(tx, mod)
        ecell = mod.get(ov.cells[(0, 0)])
        tgrp = cell_children_group(mod, ecell, 9)

        def add_ext_ref(base_raw: int, pos):
            rk = tx.allocator.allocate()
            node = RecordNode.new(
                mod.spec, 'REFR', mod.codec.encode(rk),
                [
                    Subrecord('NAME', struct.pack('<I', base_raw)),
                    Subrecord('DATA', struct.pack('<6f', *pos, 0.0, 0.0, 0.0)),
                ],
                0x0, mod.adapter.header_tail(),
            )
            tgrp.append(node)
            return rk

        bed_key = add_ext_ref(0x000100, (11.0, 20.5, 169.0))
        wall_key = add_ext_ref(0x000100, (10.0, 20.0, 169.0))
        cap_key = add_ext_ref(0x000100, (11.2, 20.2, 169.0))
        mod.get(cap_key).flags = 0x800  # Initially Disabled corridor end-cap must NEVER get XESP!
        shower_key = add_ext_ref(0x000100, (12.0, 21.0, 169.0))
        sink_key = add_ext_ref(0x000100, (13.0, 21.0, 169.0))
        toilet_key = add_ext_ref(0x000100, (14.0, 21.0, 169.0))

        placed = [
            (bed_key, 'FURN', 'BedModern01', Transform.at(11.0, 20.5, 169.0)),
            (wall_key, 'STAT', 'OphExtPodSmRndWall01', Transform.at(10.0, 20.0, 169.0)),
            (cap_key, 'STAT', 'OpgExtAddOn_Cover_ExSm01', Transform.at(11.2, 20.2, 169.0)),
            (shower_key, 'STAT', 'BathModShower01', Transform.at(12.0, 21.0, 169.0)),
            (sink_key, 'STAT', 'BathIndSink01', Transform.at(13.0, 21.0, 169.0)),
            (toilet_key, 'MSTT', 'IH_BathModToilet01', Transform.at(14.0, 21.0, 169.0)),
        ]
        rooms = [HabRoom(1, 'Round Hab 1', (10.0, 20.0, 170.5), (5.0, 5.0, 2.5), Transform.at(10.0, 20.0, 170.5), 'Round')]

        # 1. Room furnishing terminal (with wall mount, kind=0/flags=0x08 ISET, UNAM, and workshop item link!)
        _add_location_keywords(mod, ov.location.node, (KW_LOC_PLAYER_HOUSE, KW_LOC_HOUSE, KW_LOC_SETTLEMENT))
        lctn_kws = [
            int.from_bytes(ov.location.node.get('KWDA').data[i:i + 4], 'little')
            for i in range(0, len(ov.location.node.get('KWDA').data), 4)
        ]
        assert KW_LOC_PLAYER_HOUSE.local_id in lctn_kws and KW_LOC_HOUSE.local_id in lctn_kws

        airlock_tr = Transform((29.38, -22.55, 179.50), (0.0, 0.0, 4.7124), 1.0)
        term_mount, house_mount = _choose_entrance_wall_mounts(
            [(FormKey(SF, 0x9999), 'STAT', 'GenAirlock_IntExSm01', airlock_tr)], rooms, 179.50,
        )
        assert abs(term_mount.position[2] - 179.50) < 0.01
        assert abs(house_mount.position[2] - (179.50 + 1.32)) < 0.01
        assert math.hypot(term_mount.position[0] - house_mount.position[0], term_mount.position[1] - house_mount.position[1]) > 0.7

        hw = _add_exterior_home_workshop(
            tx, ov, (10.0, 20.0), 169.0, (50.0, 50.0), activator_transform=house_mount, enabled=True,
        )
        assert mod.get(hw.activator).flags == 0x400
        assert mod.get(hw.activator).get('XLKR') is not None

        rt = wire_room_furnishing_terminal(
            tx, lo, ov, placed, rooms,
            editor_prefix='PFTest', home_name='Abyssal Retreat',
            terminal_pos=term_mount.position, terminal_rot=term_mount.rotation,
            workshop_activator=hw.activator,
        )
        assert rt['enabled'] is True
        assert rt['rooms'] == 1
        assert rt['linked_items'] == 1  # bed promoted to persistent AllRoomItems; structural wall, disabled cap & bath untouched!
        assert (mod.get(bed_key).flags & 0x400) != 0 and mod.get(bed_key).get('XESP') is None
        assert mod.get(wall_key).get('XESP') is None
        assert mod.get(cap_key).get('XESP') is None and (mod.get(cap_key).flags & 0x800)
        tmlm = mod.get(FormKey.parse(rt['tmlm']))
        vm_tmlm = Vmad.decode(tmlm.get('VMAD').data)
        furn_scr = vm_tmlm.script('PFHomeFurnTerminal')
        assert furn_scr is not None
        assert furn_scr.property('RoomNames').value == ['Round Hab 1']
        assert len(furn_scr.property('Chunk0').value) == 1
        assert furn_scr.property('Index0').value == [1]
        isets = [struct.unpack('<HHI', f.data) for f in tmlm.fields if f.signature == 'ISET']
        assert all(kind == 1 and flags == 0x0C for kind, _, flags in isets)
        assert len([f for f in tmlm.fields if f.signature == 'TNAM']) == len(isets)

        # Verify landing pad stair extension reaches the seabed cleanly
        pad_by_cell: dict = {}
        stairs = _extend_landing_pad_stairs(
            pad_by_cell, ov, {'main_pad': None, 'synthesized_pad': True, 'pad_rot': (0.0, 0.0, 0.0)},
            pad_x=50.0, pad_y=60.0, eff_pad_z=189.5, eff_seamount_z=175.5,
        )
        assert stairs == 5  # 1 corner landing + 3 Lg flights + 1 MedBot finishing flight

        # 2. Interactive bathrooms + kitchen sink + coffee machine + working vanilla Refrigerator CONT
        coffee_key = add_ext_ref(0x000100, (13.5, 21.0, 169.8))
        placed.append((coffee_key, 'STAT', 'CoffeeBrewingMachine01', Transform.at(13.5, 21.0, 169.8)))
        bath = wire_interactive_bathrooms(tx, lo, ov, placed, editor_prefix='PFTest')
        assert bath == {'showers_wired': 1, 'sinks_wired': 1, 'toilets_wired': 1}
        cof = wire_coffee_machines(tx, lo, ov, placed, editor_prefix='PFTest')
        assert cof['machines_wired'] == 1
        assert cof['coffee_item'] == str(VANILLA_COFFEE_ALCH)
        # Verify coffee machine, shower & sink REFRs were swapped directly to clickable mesh ACTIs with VMAD
        assert mod.get(coffee_key).get('VMAD') is not None
        assert mod.get(shower_key).get('VMAD') is not None
        sink_vm = Vmad.decode(mod.get(sink_key).get('VMAD').data)
        assert sink_vm.script('PFWaterFixtureToggle').property('DispenseItem').value.form_id == VANILLA_DISTILLED_WATER_ALCH.local_id
        fcont = _make_vanilla_fridge_container(tx, lo, 'PFTest_FridgeCONT')
        assert fcont is not None
        assert b'Fridge01.nif' in mod.get(fcont).get('MODL').data
        gfurn = _make_vanilla_galley_workbench(tx, lo, 'PFTest_GalleyFURN')
        assert gfurn is not None and mod.get(gfurn).get('WBDT').data == b'\x05'
        assert b'Stove01.nif' in mod.get(gfurn).get('MODL').data
        sb_acti = _make_shipbuilder_activator(tx, lo, 'PFTest_ShipbuilderACTI', hw.activator)
        assert sb_acti is not None
        assert Vmad.decode(mod.get(sb_acti).get('VMAD').data).script('PFShipbuilderActivator') is not None
        assert 'voliialphaplanetdata' in OCEAN_PLANET_PRESETS

        # 3. Classified Ads Mission Board + GalBank closing quest + Deed
        mm_key = FormKey('ShowcaseHome.esm', 0x999)
        qrep = build_classified_home_quest(
            tx, lo, ov,
            editor_prefix='PFTest', home_name='Abyssal Retreat', planet_name='Porrima II',
            lat_deg=6.0, lon_deg=72.0, price=125000, map_marker=mm_key,
            place_city_boards=True,
        )
        qnode = mod.get(FormKey.parse(qrep['quest']))
        qflags, _ = struct.unpack_from('<IB', qnode.get('DNAM').data)
        assert qflags == 0x00080001
        q_kws = [int.from_bytes(qnode.get('KWDA').data[i:i + 4], 'little') for i in range(0, len(qnode.get('KWDA').data), 4)]
        assert KW_LOC_PLAYER_HOUSE.local_id in q_kws
        # Verify exact Mission Board INDX stage flags (Stage 5 = 0x0040 Ready, Stage 10 = 0x0008 Accept)
        indxs = {struct.unpack('<HH', f.data)[0]: struct.unpack('<HH', f.data)[1] for f in qnode.fields if f.signature == 'INDX'}
        assert indxs[5] == 0x0040 and indxs[10] == 0x0008
        # Verify QMTY/KWDA come after ANAM/ALED (matching vanilla Starfield.esm MB_* quests)
        sigs = [f.signature for f in qnode.fields]
        assert sigs.index('NEXT') < sigs.index('INDX') < sigs.index('ANAM') < sigs.index('QMTY') < sigs.index('KWDA')
        assert 'ALUA' in sigs  # Broker alias uses Unique Actor (Landry Hollifeld)
        vm_q = Vmad.decode(qnode.get('VMAD').data)
        assert vm_q.script('PFClassifiedHomeQuest').property('Price').value == 125000
        assert vm_q.script('PFClassifiedHomeQuest').property('BrokerAlias').value.alias == 0

        # Deed BOOK readable text
        deed = mod.get(FormKey.parse(qrep['deed_book']))
        assert b'Abyssal Retreat' in deed.get('DESC').data
        assert b'125,000 Credits' in deed.get('DESC').data

        # Classified Ads ACTI has LocTypePlayerHouse in KWDA for multi-mod deduplication
        bacti = mod.get(FormKey.parse(qrep['classified_board_acti']))
        assert int.from_bytes(bacti.get('KWDA').data[:4], 'little') == KW_LOC_PLAYER_HOUSE.local_id
        assert Vmad.decode(bacti.get('VMAD').data).script('PFClassifiedBoard') is not None


def test_navmesh_v17_codec_clipping_and_external_links():
    from pyfield.games.starfield.navmesh import (
        NAVI_KEY,
        NAVM_MAGIC,
        NAVM_VERSION,
        TRI_EDGE0_EXT,
        TRI_EDGE1_EXT,
        TRI_EDGE2_EXT,
        NavMeshData,
        NavObstacle,
        NavTriangle,
        _carve_obstacles,
        build_worldspace_navmeshes,
        encode_nvnm,
        make_quad_strip_triangles,
        pack_cell_grid,
        parse_nvnm,
    )

    # 1. NVNM v17 round-trip encode -> parse (including grid cell_dx/cell_dy = span / divisor)
    mesh = NavMeshData(
        vertices=[(0.0, 0.0, 10.0), (24.0, 0.0, 10.0), (12.0, 18.0, 10.0)],
        vertex_flags=[1, 1, 1],
        triangles=[NavTriangle(0, 1, 2, 0xFFFF, 0xFFFF, 0xFFFF, 3.0, 0, 0x18, 0)],
        world_raw=0x01000800,
        cell_or_grid=pack_cell_grid(0, 0),
        is_exterior=True,
    )
    raw = encode_nvnm(mesh)
    assert raw[-4:] == struct.pack('<HH', 12, 8)
    parsed = parse_nvnm(raw)
    assert len(parsed.vertices) == 3 and len(parsed.triangles) == 1
    assert parsed.world_raw == 0x01000800 and parsed.cell_or_grid == 0
    # Verify spatial grid encodes cell_dx = span_x / divisor and cell_dy = span_y / divisor
    grid_off = 16 + (4 + 3 * 16) + (4 + 1 * 21) + 4 + 16
    div, cell_dx, cell_dy = struct.unpack_from('<Iff', raw, grid_off)
    assert div == 2
    assert abs(cell_dx - 12.0) < 1e-4 and abs(cell_dy - 9.0) < 1e-4

    # 2. Cross-cell navmesh strip straddling y = 0 (cells (0, -1) and (0, 0)) -> exact reciprocal links + NAVI!
    sf = _make_synthetic_master()
    with sf.transaction() as tx:
        navi = tx.new_record('NAVI', None, local_id=NAVI_KEY.local_id)
        navi.node.fields = [Subrecord('NVER', struct.pack('<I', NAVM_VERSION)), Subrecord('NVPP', b'\x00' * 8)]
    lo = LoadOrder([sf])
    mod = Plugin.create('NavTest.esm', 'starfield', [SF], flags=0x1)
    mod.set_master_kinds({SF: 'full'})
    with mod.transaction() as tx:
        ov = _make_dummy_overlay(tx, mod)
        wrld = tx.new_record('WRLD', 'NavTestWorld', local_id=0x800)
        ecell_s = tx.new_record('CELL', 'NavTestExt0m1', local_id=0x804)
        ov.world = wrld
        ov.cells[(0, -1)] = ecell_s.form_key
        # Walkable floor strip spanning y = -4.0 .. +4.0 across y = 0, plus duplicate/non-manifold overlap!
        strip = make_quad_strip_triangles(Transform.at(10.0, 0.0, 179.5), -2.0, 2.0, -4.0, 4.0, 0.0, step=2.0)
        strip_with_dups = strip + strip[:4]
        # Verify NavObstacle carves triangles inside a placed table footprint cleanly while leaving aisles intact
        table_obs = NavObstacle(Transform.at(10.0, 2.0, 179.5), -0.6, 0.6, -0.6, 0.6, 0.0, 0.8)
        carved_strip, n_carved = _carve_obstacles(strip, [table_obs])
        assert n_carved >= 2 and len(carved_strip) > 0
        rep = build_worldspace_navmeshes(tx, lo, ov, [], extra_triangles=strip_with_dups, emit_navi=False)

    assert rep['navms_created'] == 2
    assert rep['external_links'] >= 2  # bidirectional cross-cell border links!
    assert mod.find(NAVI_KEY.local_id) is None  # default emit_navi=False preserves PNDT map markers & fast travel!
    navms = list(mod.records('NAVM'))
    assert len(navms) == 2
    by_fid = {}
    for nm in navms:
        assert nm.flags == 0x40000
        assert nm.get('NVNM') is not None and nm.get('MNAM') is not None
        dec = parse_nvnm(nm.get('NVNM').data)
        by_fid[nm.form_id] = dec
        assert len(dec.external_connections) >= 1
        assert any((t.ext_flags & (TRI_EDGE0_EXT | TRI_EDGE1_EXT | TRI_EDGE2_EXT)) != 0 for t in dec.triangles)
        # Strictly 0 asymmetric internal edges!
        for ti, t in enumerate(dec.triangles):
            for ei, ev in enumerate((t.e0, t.e1, t.e2)):
                if ev != 0xFFFF and not (t.ext_flags & (TRI_EDGE0_EXT << ei)):
                    nb = dec.triangles[ev]
                    assert ti in (nb.e0, nb.e1, nb.e2)
    # Strictly 100% reciprocal cross-cell 11-byte external connections (including target edge index!)
    for fid, dec in by_fid.items():
        for ti, t in enumerate(dec.triangles):
            for ei, ev in enumerate((t.e0, t.e1, t.e2)):
                if t.ext_flags & (TRI_EDGE0_EXT << ei):
                    _, tgt_fid, tgt_tri, tgt_edge = dec.external_connections[ev]
                    assert tgt_edge in (0, 1, 2)
                    tgt_dec = by_fid[tgt_fid]
                    t2 = tgt_dec.triangles[tgt_tri]
                    assert (t2.ext_flags & (TRI_EDGE0_EXT << tgt_edge)) != 0
                    back_ev = (t2.e0, t2.e1, t2.e2)[tgt_edge]
                    assert tgt_dec.external_connections[back_ev][1:] == (fid, ti, ei)
